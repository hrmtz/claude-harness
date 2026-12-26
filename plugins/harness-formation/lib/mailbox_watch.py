"""One reader per relay. Only complete rows' routing metadata crosses the pipe."""
import fcntl
import json
import os
import select
import signal
import subprocess
import sys


def stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def saved_sequence(path):
    # An append publishes .seq after the row, under this lock. Retry next tick
    # rather than interpreting an in-flight update as disaster recovery.
    try:
        with open(path + ".lock", "rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            with open(path + ".seq", "rb") as counter:
                saved = counter.read(32).rstrip(b"\n")
    except FileNotFoundError:
        return None
    return int(saved) if saved.isdigit() else None


class Mailbox:
    def __init__(self, path, agent):
        self.path = path
        self.agent = agent
        self.seen = None
        self.offset = self.log_high = self.high = 0

    def scan(self):
        if self.seen == stamp(os.stat(self.path)):
            return []

        # Bind the byte limit to the opened file, even if retention races stat.
        with open(self.path, "rb") as log:
            current = stamp(os.fstat(log.fileno()))
            size = current[2]
            resume = self.seen and current[:2] == self.seen[:2] and size > self.seen[2]
            offset = self.offset if resume else 0
            if offset:
                # A truncate can regrow past the cursor between polls. Check the
                # last committed LF before treating the suffix as a new record.
                log.seek(offset - 1)
                if log.read(1) != b"\n":
                    offset = 0
            saved = None
            # After a restore the first writer may recreate .seq later. Keep
            # checking on growth until the log catches up or confirms a reset.
            if self.seen and (not offset or self.log_high < self.high):
                saved = saved_sequence(self.path)
                # A touch by mailbox_init and a same-size truncate/rewrite
                # differ only in whether the writer advanced its counter.
                if current[:3] == self.seen[:3] and saved in (None, self.high):
                    self.seen = current
                    return []
            log.seek(offset)

            reset = saved is not None and saved < self.high
            high = self.log_high if offset else 0
            messages = []
            while offset < size:
                line = log.readline(size - offset)
                if not line.endswith(b"\n"):
                    break
                offset += len(line)
                try:
                    row = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                seq = row.get("seq") if isinstance(row, dict) else None
                if isinstance(seq, float) and seq.is_integer():
                    seq = int(seq)
                if type(seq) is not int or not 0 < seq <= 2**63 - 1:
                    continue
                high = max(high, seq)
                if self.seen and (reset or seq > self.high) and row.get("to") == self.agent:
                    sender = row.get("from")
                    if not isinstance(sender, str):
                        sender = ""
                    messages.append((seq, "".join(c for c in sender if c.isprintable())))

        # Retention preserves .seq. A stale counter alone cannot prove a reset.
        self.log_high = high
        if reset and high == saved:
            print(f"sequence generation moved backwards; re-anchor seq={self.high} -> 0", file=sys.stderr)
        else:
            if reset:
                messages = [msg for msg in messages if msg[0] > self.high]
            high = max(self.high, high)

        # Remember the observed size separately from the last newline. A torn
        # tail costs no work on idle ticks and is read again when it grows.
        self.seen, self.offset, self.high = current, offset, high
        return messages


def main(path, agent, interval):
    mailbox = Mailbox(path, agent)
    mailbox.scan()
    watcher = None
    poll = select.poll()
    # Mask 0 asks for no events: poll still reports POLLERR/POLLHUP on Darwin
    # and Linux, which is how a closed relay end shows up here.
    poll.register(sys.stdout, 0)
    if os.environ.get("FORMATION_RELAY_FORCE_POLL") != "1":
        try:
            # Watch the directory so atomic replacement does not lose the watch.
            watcher = subprocess.Popen(
                ["inotifywait", "-mq", "-e", "modify,close_write,create,moved_to",
                 "--format", "%e", "--", os.path.dirname(path) or "."],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        except OSError:
            pass
    try:
        if watcher:
            poll.register(watcher.stdout, select.POLLIN)
        print(mailbox.high, "inotify" if watcher else "polling", flush=True)
        while True:
            for fd, _ in poll.poll(1000 if watcher else interval):
                if fd == sys.stdout.fileno():
                    return
                if not os.read(fd, 65536):
                    poll.unregister(fd)
                    watcher.stdout.close()
                    watcher.wait()
                    watcher = None
                    print("mailbox watch: monitor exited, mode=polling", file=sys.stderr)
            try:
                for seq, sender in mailbox.scan():
                    print(seq, sender, sep="\t")
            except (BlockingIOError, FileNotFoundError):
                pass
            except OSError as error:
                print(f"mailbox watch: {error}", file=sys.stderr)
            print(flush=True)  # Keep server and approval checks independent of mail.
    finally:
        if watcher:
            watcher.terminate()
            watcher.wait()


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        main(sys.argv[1], sys.argv[2], max(1, int(float(sys.argv[3]) * 1000)))
    except BrokenPipeError:
        sys.exit(0)
