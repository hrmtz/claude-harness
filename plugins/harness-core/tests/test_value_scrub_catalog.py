"""Run the #374 catalog against the installed hook layout, without external helpers."""
import json
import os
import re
import shutil
import subprocess
import time
import unittest

if __package__:
    from .value_scrub_fixture import HOOKS, ValueScrubFixture
else:
    from value_scrub_fixture import HOOKS, ValueScrubFixture

VALUE = "aB2" * 12
MASK = "<REDACTED>"


class CatalogControls(ValueScrubFixture):
    def test_missing_scan_prerequisites_warn_and_leave_the_value_unconfirmed(self):
        event = {"tool_response": {"stdout": "SERVICE_TOKEN=" + VALUE},
                 "transcript_path": str(self.path)}
        self.path.write_text(json.dumps(event["tool_response"]) + "\n")
        self.assertIn(VALUE, self.path.read_text())
        tools = self.home / "bin"
        tools.mkdir()
        for name in ("bash", "cat", "dirname", "mkdir", "python3", "grep", "sed"):
            (tools / name).symlink_to(shutil.which(name))
        lib = self.home / "lib.sh"
        log = self.home / ".claude/state/hook_logs/hooks.log"
        for reason in ("missing jq", "missing lib.sh", "no transcript"):
            with self.subTest(reason=reason):
                if reason == "missing jq":
                    reply = self.run_hook(event, PATH=str(tools))
                elif reason == "missing lib.sh":
                    saved = lib.rename(self.home / "saved-lib.sh")
                    try:
                        reply = self.run_hook(event)
                    finally:
                        saved.rename(lib)
                else:
                    reply = self.run_hook(dict(event, transcript_path=str(self.home / "missing.jsonl")))
                context = json.loads(reply)["hookSpecificOutput"]["additionalContext"]
                self.assertIn("scan FAILED", context)
                self.assertIn("may remain", context)
                self.assertNotIn("sanitized", context)
                line = log.read_text().splitlines()[-1]
                self.assertIn(reason, line)
                self.assertRegex(line, r"elapsed_ms=\d+ tool_output_bytes=(\d+|unknown) transcript_bytes=unknown$")
                self.assertNotIn(VALUE, reply + log.read_text())
                self.assertIn(VALUE, self.path.read_text())

        self.assertIn("sanitized", self.run_hook(event))
        self.assertNotIn(VALUE, self.path.read_text())

    def fake_scanner(self, delay, code):
        scanner = self.home / "credential_value_scrub.sh"
        scanner.write_text('if [[ $1 == --scan ]]; then\n'
                           f'    cat >/dev/null; sleep {delay}; echo private-diagnostic >&2; exit {code}\n'
                           'fi\n' + scanner.read_text())

    def test_scanner_exit_is_not_a_reply_deadline(self):
        self.fake_scanner(0.05, 124)
        self.path.write_text('{"private":"記録"}\n')
        output = "出力 " + VALUE
        reply = self.run_hook({"transcript_path": str(self.path), "tool_output": output,
                               "tool_input": {"command": "private-input"}})
        self.assertIn("scan FAILED", reply)
        log = (self.home / ".claude/state/hook_logs/hooks.log").read_text()
        self.assertEqual(len(log.splitlines()), 1)
        self.assertIn("scan FAILED reason=scanner_exit exit=124", log)
        self.assertGreaterEqual(int(re.search(r"elapsed_ms=(\d+)", log)[1]), 50)
        self.assertIn(f"tool_output_bytes={len(output.encode())} ", log)
        self.assertIn(f"transcript_bytes={self.path.stat().st_size}", log)
        for forbidden in ("deadline", VALUE, "private", "記録", "出力", self.path.name):
            self.assertNotIn(forbidden, log + reply)

    def test_deadline_and_late_scanner_exit_are_logged_separately(self):
        program = self.home / "credential_value_scrub.py"
        program.write_text(program.read_text().replace("SCAN_TIMEOUT = 7", "SCAN_TIMEOUT = 0.2"))
        self.fake_scanner(0.5, 23)
        self.path.touch()
        reply = self.run_hook({"transcript_path": str(self.path), "hook_event_name": "PostToolUseFailure",
                               "error": VALUE})
        self.assertIn("scan FAILED", reply)
        log = self.home / ".claude/state/hook_logs/hooks.log"
        deadline = time.monotonic() + 5
        while "phase=background" not in log.read_text() and time.monotonic() < deadline:
            time.sleep(0.05)
        first, late = [line for line in log.read_text().splitlines() if "elapsed_ms=" in line]
        self.assertIn("reason=reply_deadline", first)
        self.assertIn("reason=scanner_exit exit=23 phase=background", late)
        self.assertGreaterEqual(int(re.search(r"elapsed_ms=(\d+)", late)[1]), 500)
        for line in (first, late):
            self.assertIn(f"tool_output_bytes={len(VALUE)} transcript_bytes=0", line)
        for forbidden in (VALUE, "private-diagnostic", self.path.name):
            self.assertNotIn(forbidden, log.read_text() + reply)

    def test_supervisor_logs_only_the_exception_class(self):
        path = self.home / ".grok/private-location/updates.jsonl"
        path.parent.mkdir(parents=True)
        path.touch()
        reply = self.run_hook({"transcript_path": str(path), "toolResponse": VALUE})
        log = (self.home / ".claude/state/hook_logs/hooks.log").read_text()
        self.assertIn("scan FAILED", reply)
        self.assertIn("reason=ValueError", log)
        self.assertIn(f"tool_output_bytes={len(VALUE)} transcript_bytes=0", log)
        self.assertNotIn("private-location", log + reply)
        self.assertNotIn(VALUE, log + reply)

    def test_fast_clean_scan_skips_the_success_log_and_returns_an_empty_reply(self):
        self.path.touch()
        self.assertFalse(self.run_hook({"transcript_path": str(self.path), "tool_output": "abc"}))
        log = self.home / ".claude/state/hook_logs/hooks.log"
        if log.exists():
            self.assertNotIn("scan OK", log.read_text())
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)

    def test_expired_scan_stops_its_child_and_reports_failure_once(self):
        # Shorten both timers only in this fixture.
        program = self.home / "credential_value_scrub.py"
        program.write_text(program.read_text().replace("SCAN_TIMEOUT = 7", "SCAN_TIMEOUT = 1")
                           .replace("SCAN_LIMIT = 180", "SCAN_LIMIT = 3"))
        tools = self.home / "bin"
        tools.mkdir()
        grep = tools / "grep"
        grep.write_text('#!/bin/sh\necho "$$" > "$HOME/grep.pid"\nexec sleep 30\n')
        grep.chmod(0o700)
        event = {"transcript_path": str(self.path), "tool_response": {"stdout": "SERVICE_TOKEN=" + VALUE}}
        self.path.write_text(json.dumps(event["tool_response"]) + "\n")
        reply = self.run_hook(event, PATH=f"{tools}{os.pathsep}{os.environ['PATH']}")
        self.assertIn("scan FAILED", reply)
        log = self.home / ".claude/state/hook_logs/hooks.log"
        line = log.read_text().splitlines()[0]
        self.assertIn("scan FAILED reason=reply_deadline", line)
        self.assertGreaterEqual(int(re.search(r"elapsed_ms=(\d+)", line)[1]), 1000)
        output = json.dumps(event["tool_response"], separators=(",", ":")).encode()
        self.assertIn(f"tool_output_bytes={len(output)} ", line)
        self.assertIn(f"transcript_bytes={self.path.stat().st_size}", line)
        self.assertNotIn(self.path.name, line)
        deadline = time.monotonic() + 10
        while "phase=background" not in log.read_text() and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertIn("scan FAILED reason=scan_limit phase=background", log.read_text())
        self.assertIn("in-place rewrite FAILED", log.read_text())
        child = int((self.home / "grep.pid").read_text())
        with self.assertRaises(ProcessLookupError):
            os.kill(child, 0)
        self.assertIn(VALUE, self.path.read_text())
        clean = {"transcript_path": str(self.path)}
        notice = self.run_hook(clean)
        self.assertIn("earlier", notice)
        self.assertIn("FAILED", notice)
        self.assertNotIn(VALUE, reply + notice + log.read_text())
        self.assertFalse(self.run_hook(clean))

    def test_generated_rules_fit_bsd_tools(self):
        # Force every branch of the generator without matching or rewriting any data.
        # FD 3 collects the actual grep arguments, sed scripts and both writer programs.
        self.path.touch()
        event = {"transcript_path": str(self.path), "tool_output": "fixture"}
        script = r'''
            exec 3>&1
            grep() {
                cat >/dev/null
                if [[ $2 == -f ]]; then cat "$3" >&3; else printf '%s\n' "${@: -1}" >&3; fi
            }
            sed() { cat; printf '%s\n' "${@: -1}" >&3; }
            python3() { :; }
            source "$0" >/dev/null
            (( ${#SCRUB_RULES[@]} == 2 * (${#PATTERNS[@]} + ${#ASSIGNMENT_PREFIXES[@]}) )) || exit 1
            printf '%s\n' "${SCRUB_RULES[@]}"
        '''
        rules = subprocess.check_output(
            ["bash", "-c", script, self.home / "credential_value_scrub.sh", "--scan", self.path],
            env={"HOME": str(self.home), "PATH": os.environ["PATH"]}, input=json.dumps(event).encode(),
            timeout=10,
        )
        # Reserve 128 bytes below BSD sed's 2048-byte physical line limit.
        self.assertTrue(rules)
        self.assertLessEqual(max(map(len, rules.split(b"\n"))), 2048 - 128,
                             "generated rule leaves less than 128 bytes of BSD line headroom")

    def invoke(self, text, tool="Bash", *, content=False, plain=False):
        response = {"content": [{"text": text}]} if content else {"stdout": text}
        event = {"tool_name": tool, "tool_input": {"command": "pg_dump db"},
                 "transcript_path": str(self.path)}
        event.update({"tool_output": text} if plain else {"tool_response": response})
        # An assistant echo and a tool result can both contain the value.
        metadata = {"cwd": "/work/fixture", "timestamp": "2026-12-23T08:00:00.001Z"}
        self.path.write_text(json.dumps({"command": text, **metadata}) + "\n" + json.dumps(response) + "\n")
        reply = self.run_hook(event)
        self.assertNotIn(VALUE, reply)
        echo, record = map(json.loads, self.path.read_text().splitlines())
        output = record["content"][0]["text"] if content else record["stdout"]
        self.assertTrue(echo["command"] == output, "inconsistent rewrite across rows")
        self.assertEqual({key: echo[key] for key in metadata}, metadata)
        return reply, output

    def check_cases(self, cases, **kwargs):
        message, cleaned = self.invoke("\n".join(raw for raw, _ in cases), **kwargs)
        self.assertIn("sanitized", message)
        self.assertEqual(len(cleaned.splitlines()), len(cases))
        for i, ((_, expected), actual) in enumerate(zip(cases, cleaned.splitlines())):
            with self.subTest(case=i):
                self.assertTrue(actual == expected, "incorrect redaction")

    def test_provider_markers_and_boundaries(self):
        prefixes = ("sk-ant-", "sk-or-", "sk-proj-", "sk-", "tskey-auth-", "hf_",
                    "ghp_", "ghs_", "ghu_", "gho_", "ghr_", "github_pat_",
                    "sk_live_", "rk_live_", "cfut_", "cfat_", "xoxb-", "xoxp-",
                    "xoxa-", "xoxs-", "xoxr-", "xoxo-", "xapp-", "xwfp-", "xoxe-",
                    "xoxe.xoxb-", "xoxe-xoxp-", "xoxe.xapp-")
        cases = []
        for prefix in prefixes:
            marker = "tskey-" if prefix.startswith("tskey-") else prefix
            cases.append((prefix + VALUE * 2, marker + MASK))
        for prefix, value in (("AGE-SECRET-KEY-1", "92A" * 18), ("AIza", VALUE[:35]),
                              ("AKIA", "7M" * 8), ("ASIA", "4R" * 8)):
            cases.append((prefix + value, prefix + MASK))
        cases.extend([
            ("M" + "A" * 23 + "." + "B" * 6 + "." + "c" * 32, MASK),
            ("12345678:" + "AA" + VALUE[:33], MASK),
            ("eyJ" + VALUE + "." + VALUE + "." + VALUE, "<REDACTED_JWT>"),
            ("Authorization: bEaReR " + VALUE, "Authorization: bEaReR " + MASK),
        ])
        for host in ("discord.com", "canary.discordapp.com", "ptb.discord.com"):
            url = "https://" + host + "/api/webhooks/123456789/"
            cases.append((url + VALUE * 2, url + MASK))
        for scheme in ("https", "HTTP", "ftp"):
            url = scheme + "://fixture:"
            cases.append((url + VALUE + "@host.invalid", url + MASK + "@host.invalid"))
        for scheme, sep in (("PoStGreSQL", "://"), ("MoNgoDB+Srv", "::")):
            cases.append((scheme + sep + "fixture:" + VALUE + "@host.invalid",
                          scheme + sep + MASK + ":" + MASK + "@host.invalid"))
        self.check_cases(cases, tool="Task", content=True)

    def test_compact_replacements_keep_json_delimiters(self):
        short = "amqp" + "://u:p@h "
        message, cleaned = self.invoke("hf_" + VALUE + " " + short * 6)
        self.assertIn("sanitized", message)
        self.assertNotIn(VALUE, cleaned)
        self.assertNotIn(short, cleaned)

    def test_private_key_blocks(self):
        for kind in ("", "RSA ", "EC ", "DSA ", "OPENSSH ", "ENCRYPTED "):
            label = kind + "PRIVATE KEY-----"
            block = "-----BEGIN " + label + "\n" + VALUE * 2 + "\n-----END " + label
            with self.subTest(kind=kind):
                message, cleaned = self.invoke("before " + block + " after", "Grep")
                self.assertIn("sanitized", message)
                self.assertTrue(cleaned == "before " + MASK + " after")

    def test_private_key_needs_a_body_line(self):
        # #727: the END line is optional, but a 40+ base64 body line is required.
        label = "PRIVATE KEY-----"
        begin, end = "-----BEGIN " + label, "-----END " + label
        body = VALUE * 2
        for text in (begin + "\n" + body, begin + "\n" + body + "\n" + body,
                     begin + "\n" + body + "\n" + body + "\n" + end):
            with self.subTest(text=len(text)):
                message, cleaned = self.invoke("before " + text + " after", plain=True)
                self.assertIn("sanitized", message)
                self.assertTrue(cleaned == "before " + MASK + " after")
        for text in (begin, begin + "\n" + end, begin + "\n" + "aB2" * 13, begin + "\n" + body[:39] + "\n" + end):
            with self.subTest(text=len(text)):
                message, cleaned = self.invoke("before " + text + " after", plain=True)
                self.assertTrue(cleaned == "before " + text + " after")

    def test_encrypted_pem_headers(self):
        label = "RSA PRIVATE KEY-----"
        lines = ["-----BEGIN " + label, "Proc-Type: 4,ENCRYPTED",
                 "DEK-Info: AES-256-CBC," + "71FA" * 8, "", VALUE * 2, VALUE,
                 "-----END " + label]
        for separator in ("\n", "\r\n", "\\n"):
            with self.subTest(separator=separator):
                message, cleaned = self.invoke("before " + separator.join(lines) + " after", plain=True)
                self.assertIn("sanitized", message)
                self.assertTrue(cleaned == "before " + MASK + " after")

    def test_embedded_label_keywords(self):
        for label in ("dbPasswd", "clientSecrets", "accessTokenBackup", "serviceApiKeyPrimary",
                      "client_secret_v2", "DB_PASSWD", "user_password_hash", "clientCredentials",
                      "service_credential_code", "somePwdHash", "authInfo", "cert_data", "private_data"):
            with self.subTest(label=label):
                self.check_cases([(label + "=" + VALUE, label + "=" + MASK)])

    def test_multiline_yaml_scalars_and_child_keys(self):
        for newline in ("\n", "\r\n", "\\n"):
            for plain in (False, True):
                with self.subTest(newline=newline, plain=plain):
                    field = "secrets:" + newline + "  a_long_settings_field: public"
                    nested = "secrets:" + newline + "  SERVICE_SECRET_TOKEN: " + VALUE
                    for text in ("apiKey:" + newline + "  " + VALUE,
                                 newline.join((field, nested, "apiKey:  ", '  "' + VALUE + '"'))):
                        message, cleaned = self.invoke(text, plain=plain)
                        self.assertIn("sanitized", message)
                        self.assertTrue(cleaned == text.replace(VALUE, MASK))

    def test_labels_cli_and_yaml(self):
        prefixes = ["export Remote_TOKEN = ", "apiKey=", "clientSecret = ", "KEY = ",
                    "access_token: ", "password=", "LINE_CHANNEL_SECRET=",
                    "CHANNEL_ACCESS_TOKEN=", "secrets:\\n  SERVICE_SECRET_TOKEN: ",
                    "mysql -p", "mysqldump db -p", "mysql\t-p", "clientSecretValue = "]
        for option in ("--password", "--token", "--api-key"):
            prefixes.extend("tool " + option + sep for sep in ("=", " ", "\t"))
        cases = [(prefix + VALUE, prefix + MASK) for prefix in prefixes]
        cases.extend([
            ("key: " + "a19b" * 12, "key: " + MASK),
            ('"apiKey": "' + VALUE + '"', '"apiKey": "' + MASK + '"'),
            ("token = '" + VALUE + "'", "token = '" + MASK + "'"),
            ("token=" + VALUE[:16], "token=" + MASK),
            ("tool --password " + VALUE[:10] + "!@%" + VALUE, "tool --password " + MASK),
            ("export Remote_TOKEN = " + VALUE + "example-S", "export Remote_TOKEN = " + MASK),
        ])
        for tool in ("Bash", "mcp__local__run"):
            with self.subTest(tool=tool):
                self.check_cases(cases, tool=tool)

    def test_ordinary_source_and_configuration(self):
        lines = (
            "type Props = { password: string; }", "login form: password: assistant",
            "const apiKey = process.env.OPENAI_API_KEY;", 'token = os.environ["SERVICE_TOKEN"]',
            "API_TOKEN=" + "$" + "{API_TOKEN:-unset}", "tokenizer_path=/models/llama/tokenizer.json",
            "secretName: my-app-tls-certificate", "self.secret_manager = SecretManagerClient(project)",
            "token = tokenizer.encode(sample_text)", "PASSWORD=********", "password=replace_me",
            'token_type: "bearer_access_refresh"', "password: ENC[" + "AES256_GCM,data:example,iv:example]",
            "/etc/passwd: root:x:0:0:root:/root:/bin/bash", "input_tokens: " + "9" * 18,
            "task-" + "abc4" * 12, "secrets:\\n  a_long_settings_field: a public value",
            "keyboard=international-layout", "authority=service.internal.invalid",
            "CRED_KEYWORDS = STRONG_CRED_KEYWORDS + extra",
            "token_count: " + "9" * 22, "tool --auth-token-file /home/service/config.json",
            "the secret: ordinary words describe how to use it", "key: " + "ab19" * 10,
            "mysql -p" + VALUE[:15], "tool --password " + VALUE[:15], "token=" + VALUE[:15],
            "ssh -p" + VALUE, "-----BEGIN " + "RSA PRIVATE KEY-----",
        )
        text = "\n".join(lines)
        message, cleaned = self.invoke(text, "WebFetch")
        self.assertFalse(message)
        self.assertTrue(cleaned == text)

    def test_plain_code_expressions(self):
        cases = (
            ("const clientSecret = ", 'resolveSessionContext("local")'),
            ("SESSION_TOKEN=", "resolveSessionContext(readFlags())"),
            ("max_tokens: ", "1" + "0" * 11),
            ("MAX_TOKENS=", "10" + "_00" * 5),
            ('"tokenLimit": ', "-1." + "0" * 9 + "e+12"),
            ("useAuth: ", "false"),
            ("authOptions: ", "ClientAuthorizationOptions"),
            ("oauthSchema: ", "validationSchema.string().optional()"),
        )
        for label, rhs in cases:
            with self.subTest(label=label):
                text = label + rhs
                self.assertEqual(self.invoke(text), ("", text))
        # A neighboring literal with the very same label must still be scrubbed.
        self.check_cases([(label + rhs + ", " + label + VALUE, label + rhs + ", " + label + MASK)
                          for label, rhs in cases])

    def test_word_chains_on_sensitive_fields_are_redacted(self):
        floor = "Blue" + "Lake" + "Sand" + "Dune"
        self.assertEqual(len(floor), 16)
        call = "clientSecret: " + "ResolveSessionContext()"
        annotation = "authOptions: " + "ClientAuthorizationOptions"
        cases = (
            ("password: ", ""),
            ("service:\n  apiKey: ", ""),
            ("type Props = { key: ", "; }"),
            ("clientSecretOptions: ", ""),
            ("cert_data: ", ""),
            ("somePwdHash: ", ""),
            (call + ", " + annotation + ", keyValue: ", ""),
        )
        for value in (floor, floor + "Trail"):
            for before, after in cases:
                with self.subTest(field=before, length=len(value)):
                    message, cleaned = self.invoke(before + value + after)
                    self.assertIn("sanitized", message)
                    self.assertTrue(cleaned == before + MASK + after)

    def test_numeric_setting_exclusion_counts_at_most_twelve_digits(self):
        labels = [name + sep
                  for suffix in ("tokens", "count", "limit")
                  for name in ("secret" + suffix.title(), "secret_" + suffix, "secret-" + suffix,
                               "SECRET_" + suffix.upper(), "SECRET-" + suffix.upper())
                  for sep in (": ", "=")]
        # Plain 12- and 13-digit values fall below the 16-character detection floor.
        # Inspect the scan input directly. Only the protected separator moves to a new line.
        twelve = "1" + "0" * 11
        over_limit = "; ".join(label + twelve + "0" for label in labels)
        text = "maxTokens=" + twelve + "; " + over_limit
        protected = subprocess.check_output(
            ["bash", "-c", '''trap 'printf %s "$code_input"' EXIT; source "$0"''',
             self.home / "credential_value_scrub.sh", "--scan", self.path, "--rules"],
            env={"HOME": str(self.home), "PATH": os.environ["PATH"]},
            input=json.dumps({"tool_output": text}), text=True, timeout=10,
        )
        with self.subTest(digits="12/13"):
            self.assertTrue(protected == "maxTokens\n=" + twelve + "; " + over_limit,
                            "only the 12-digit setting should be protected")

        values = ("1" + "0" * 15, "1" + "0" * 18, "1" + "_000" * 4, "-1." + "0" * 10 + "e+12")
        self.check_cases([(label + value, label + MASK) for label in labels for value in values])

    def test_code_exclusions_require_a_whole_unquoted_value(self):
        type_name = "ClientAuthorizationOptions"
        number = "1" + "0" * 16
        cases = (
            ('authOptions: "', type_name, '"'),
            ('max_tokens: "', number, '"'),
            ("authOptions: ", type_name + VALUE, ""),
            ("max_tokens: ", number + VALUE, ""),
            ("auth_account: ", number, ""),
            ("apiKey = ", "flag:" + type_name, ""),
            ('apiKey="', "maxTokens=" + number, '"'),
            ("clientSecret = resolveSessionContext(apiKey: ", VALUE, ")"),
        )
        self.check_cases([(before + value + after, before + MASK + after)
                          for before, value, after in cases])

    def test_legacy_uppercase_assignments_remain_protected(self):
        # Dev already treated these two #346 controls as sensitive.
        self.check_cases([(key + "=" + value, key + "=" + MASK)
                          for key, value in (("CREDENTIAL_PATH", "/home/service/config.json"),
                                             ("TOKEN_URL", "https://service.invalid/catalog"))])

    def test_kimi_wire_assignments(self):
        reasoning = "reasoning_content"
        history = "file-history/" + "a1b2" * 16 + "@v12"

        def think(value, **extra):
            return {"type": "context.append_loop_event", "agentId": "main",
                    "event": {"type": "content.part", "part": {
                        "type": "think", "think": "fixture", "reasoningKey": value, **extra}}}

        def tracked(value, **extra):
            return {"type": "file_history.tracked", "agentId": "main", "path": "note.txt",
                    "entry": {"key": value, "version": 12, "size": 6, **extra}}

        path = self.home / ".kimi-code/sessions/work/s/agents/main/wire.jsonl"
        path.parent.mkdir(parents=True)
        event = {"session_id": "s", "hook_event_name": "PostToolUse", "tool_name": "Bash"}
        clean = (json.dumps(think(reasoning), separators=(",", ":")) + "\n"
                 + json.dumps(tracked(history)) + "\n")
        path.write_text(clean)
        for output in (clean, think(reasoning), tracked(history)):
            self.assertFalse(self.run_hook({**event, "tool_output": output}))
        self.assertEqual(path.read_bytes(), clean.encode())

        # These siblings alone must trigger the scanner, even beside a wire reference.
        siblings = [
            (think(reasoning, otherKey=VALUE[:32]), think(reasoning, otherKey=MASK)),
            (tracked(history, otherKey=VALUE[:32]), tracked(history, otherKey=MASK)),
        ]
        controls = [
            (think(VALUE[:16]), think(MASK)),
            (think(reasoning + "_extra"), think(MASK)),
            (think(reasoning, type="text"), think(MASK, type="text")),
            (tracked(VALUE), tracked(MASK)),
            (tracked(history + "x"), tracked(MASK)),
            (tracked(history[:-2]), tracked(MASK)),
            (tracked(history.replace("a1", "a", 1)), tracked(MASK)),
            (tracked(history.replace("a", "A")), tracked(MASK)),
            (think(reasoning, apiKey=reasoning), think(reasoning, apiKey=MASK)),
            (tracked(history, apiKey=history), tracked(history, apiKey=MASK)),
            ({"child": {"key": history}, **tracked(history)},
             {"child": {"key": MASK}, **tracked(history)}),
            ({"reasoningKey": reasoning}, {"reasoningKey": MASK}),
            ({"entry": {"key": history}}, {"entry": {"key": MASK}}),
        ]
        for pairs in (siblings, controls):
            mixed = "".join(json.dumps(row) + "\n" for row, _ in pairs)
            path.write_text(clean + mixed)
            self.assertIn("sanitized", self.run_hook({**event, "tool_output": mixed}))
            self.assertTrue(path.read_bytes().startswith(clean.encode()))
            self.assertEqual([json.loads(row) for row in path.read_text().splitlines()[2:]],
                             [expected for _, expected in pairs])

    def test_references_next_to_assignments(self):
        digest = "ab19" * 10
        references = ("key: " + digest, "const apiKey = process.env.OPENAI_API_KEY;",
                      "token = tokenizer.encode(sample_text)", "secretName: my-app-tls-certificate",
                      "input_tokens: " + "9" * 18, "tokenizer_path=/models/llama/tokenizer.json",
                      'token_type: "bearer_access_refresh"', "self.secret_manager = SecretManagerClient(project)",
                      "/etc/passwd: root:x:0:0:root:/root:/bin/bash", "secrets:\\n  a_long_settings_field: public",
                      "tool --auth-token-file=/home/service/config.json")
        cases = [(ref, ref) for ref in references]
        cases.extend([("api_key: " + digest, "api_key: " + MASK),
                      ("token=" + VALUE, "token=" + MASK)])
        self.check_cases(cases)
        self.check_cases([("api_key: " + digest, "api_key: " + MASK)])

    def test_safe_shapes_and_literals_in_the_same_position(self):
        # Each safe form is paired with a literal that must still be redacted.
        pairs = (
            # Numeric constants and lock names (#450).
            ("ADVISORY_LOCK_KEY = 1234567890123456789", "ADVISORY_LOCK_KEY = ", ""),
            ("ADVISORY_LOCK_KEY=1234567890123456789", "ADVISORY_LOCK_KEY=", ""),
            ('ADVISORY_LOCK_KEY = "nightly_edges_resolve_v1"', 'ADVISORY_LOCK_KEY = "', '"'),
            ("shard_key: 1234567890123456789", "shard_key: ", ""),
            ('SHARD_KEY = re.compile(r"^nightly_edges_resolve")', 'SHARD_KEY = "', '"'),
            # Settings attributes (#347).
            ("token = settings.service_access_token", "token = ", ""),
            ("api_key=settings.SERVICE_API_KEY,", "api_key=", ","),
            ("self.token = self._settings.serviceAccessToken", "self.token = ", ""),
            ("API_KEY=config.service_api_key", "API_KEY=", ""),
            # File options (#347).
            ("tool --auth-token-file=/home/service/config.json", "tool --auth-token-file=", ""),
            ("tool --auth-token-file=secrets/service/config.json", "tool --auth-token-file=", ""),
            ("tool --private-key=/home/service/server.pem", "tool --private-key=", ""),
            # Dates in name fields (#347).
            ("key_name: release-2026-12-22", "key_name: ", ""),
            ("token_name = 2026-12-22T10:00:00Z", "token_name = ", ""),
            ('"secretName": "tls-cert-20261222"', '"secretName": "', '"'),
            # ISO-8601 timestamps in date or time names (#690: AUTH in GIT_AUTHOR_DATE).
            ('env=dict(GIT_AUTHOR_DATE="2026-01-01T00:00:00+0000",', 'env=dict(GIT_AUTHOR_DATE="', '",'),
            ("AUTH_DATE=2026-01-01T00:00:00Z", "AUTH_DATE=", ""),
            ("TOKEN_EXPIRY_TIME = '2026-01-01T00:00:00.123456+09:00'", "TOKEN_EXPIRY_TIME = '", "'"),
            ('API_KEY_TIMESTAMP="2026-01-01T00:00"', 'API_KEY_TIMESTAMP="', '"'),
        )
        text = "\n".join(safe for safe, _, _ in pairs)
        message, cleaned = self.invoke(text)
        self.assertFalse(message)
        self.assertEqual(cleaned, text)
        self.check_cases([(before + VALUE + after, before + MASK + after)
                          for _, before, after in pairs])
        # Safe rows stay intact while a neighbour is rewritten.
        self.check_cases([(safe, safe) for safe, _, _ in pairs]
                         + [("token=" + VALUE, "token=" + MASK)])

    def test_near_misses_of_safe_shapes_are_redacted(self):
        digits = "1234567890123456789"
        self.check_cases([(before + value, before + MASK) for before, value in (
            ("API_KEY = ", digits), ("SECRET_KEY=", digits), ("BLOCK_KEY=", digits),
            ("ADVISORY_LOCK_KEY = ", digits * 2),
            ("token = ", "settings." + VALUE), ("API_KEY=", "config." + VALUE),
            ("tool --private-key=", "/" + VALUE + "/" + VALUE),
            ("token = ", "2026-12-22T10:00:00Z"), ("key_name: ", "2026-12-22-" + VALUE),
            # #690: only a date or time name, only a whole timestamp, only after `=`.
            ("GIT_AUTHOR_DATE=", "2026-01-01T00:00:00Z" + VALUE),
            ("GIT_AUTHOR_DATE=", "2026-01-01T00:00:00Z-" + VALUE),
            ('AUTH_TOKEN="', "2026-01-01T00:00:00+0000"),
            ('"AUTH_DATE": "', "2026-01-01T00:00:00+0000"),
            ("AUTH_DATE=", "20260101T000000Z" + VALUE),
        )])

    def test_repeated_pem_headers_scan_in_bounded_time(self):
        label = "RSA PRIVATE KEY-----"
        header = "-----BEGIN " + label
        block = header + "\n" + VALUE * 2 + "\n-----END " + label
        def timed(text):
            started = time.monotonic()
            result = self.invoke(text + "\n" + block)
            return time.monotonic() - started, result

        size = 512 * 1024
        plain, _ = timed("ordinary words here\n" * (size // 20))
        for unit in (header, header + "\n", header + "\nProc-Type: 4,ENCRYPTED\n",
                     header + "\n" + VALUE + "\n"):
            with self.subTest(unit=unit[len(header):]):
                text = unit * (size // len(unit))
                # Compare with ordinary text so that a loaded host cannot fail this.
                elapsed, (message, cleaned) = timed(text)
                self.assertLess(elapsed, 4 * plain + 1)
                self.assertIn("sanitized", message)
                self.assertTrue(cleaned == text + "\n" + MASK)

    def test_provider_and_assignment_rules_on_separate_rows(self):
        # A label in a neighboring row must not be what lets mysql -p or a provider through.
        prefixes = ("sk-ant-", "mysql -p", "--api-key=", "serviceToken: ", "KEY=", "PASSWORD='")
        rows = [json.dumps(prefix + VALUE) for prefix in prefixes]
        expected = "".join(row.replace(VALUE, MASK).ljust(len(row)) + "\n" for row in rows)
        self.assertTrue(self.scrub_line("\n".join(rows)) == expected, "incorrect row redaction")

    def test_assignment_in_large_transcript_and_long_row(self):
        text = "SERVICE_" + "TOKEN=" + VALUE
        for size, count in ((4096, 20 * 1024**2 // 4096), (8 * 1024**2 + 4096, 1)):
            with self.subTest(row_bytes=size, rows=count):
                width = size - len(b'{"output":""}\n')
                clean = b'{"output":"' + b" " * width + b'"}\n'
                hit = b'{"output":"' + text.encode().rjust(width) + b'"}\n'
                rows = [clean] * count
                rows[0] = rows[count // 2] = rows[-1] = hit
                self.path.write_bytes(b"".join(rows))
                before = self.path.stat()
                reply = self.run_hook({"transcript_path": str(self.path), "tool_output": text})
                self.assertIn("sanitized", reply)
                masked = hit[:-1].replace(VALUE.encode(), MASK.encode()).ljust(size - 1) + b"\n"
                rows[0] = rows[count // 2] = rows[-1] = masked
                self.assertTrue(self.path.read_bytes() == b"".join(rows), "unexpected transcript bytes")
                after = self.path.stat()
                self.assertEqual((before.st_ino, before.st_mode), (after.st_ino, after.st_mode))

    def test_dense_assignments(self):
        for fragment in ("secret=", "api_key:"):
            text = fragment * (1024 * 1024 // len(fragment)) + "\nSERVICE_TOKEN=" + VALUE
            with self.subTest(fragment=fragment):
                message, cleaned = self.invoke(text)
                self.assertIn("sanitized", message)
                self.assertNotIn(VALUE, cleaned)

    def test_dense_settings_finish_or_warn_before_hook_timeout(self):
        row = "api_key = settings.api_key\n"
        text = row * (1024 * 1024 // len(row)) + "SERVICE_TOKEN=" + VALUE
        response = {"stdout": text}
        self.path.write_text(json.dumps(response) + "\n")

        def canary_left():
            return VALUE in self.path.read_text()

        self.assertTrue(canary_left(), "negative control missed the untouched canary")
        reply = self.run_hook({"tool_name": "Bash", "tool_input": {"command": "cat f"},
                               "transcript_path": str(self.path), "tool_response": response})
        context = json.loads(reply)["hookSpecificOutput"]["additionalContext"]
        self.assertNotIn(VALUE, reply)
        log = self.home / ".claude/state/hook_logs/hooks.log"
        if "FAILED" in context:
            self.assertIn("scan FAILED", log.read_text())
            self.assertIn("did not complete", context)
            self.assertIn("may remain", context)
            self.assertNotIn("sanitized", context)
            self.assertNotIn("safe to continue", context)
            deadline = time.monotonic() + 120
            while "in-place rewrite confirmed" not in log.read_text() and time.monotonic() < deadline:
                time.sleep(0.25)
        else:
            self.assertIn("sanitized", context)
        self.assertIn("in-place rewrite confirmed", log.read_text())
        self.assertNotIn(VALUE, log.read_text())
        self.assertFalse(canary_left())
        self.assertTrue(json.loads(self.path.read_text())["stdout"] == text.replace(VALUE, MASK))

    def test_only_shell_metadata_can_authorize_rotation(self):
        capture = self.home / "trust"
        (self.home / "autorotate_leaked_cred.sh").write_text(
            'printf "%s" "$LEAK_TRUST" > "$HOME/trust"\n')
        for tool, expected in (("Bash", "trusted"), ("WebFetch", "untrusted")):
            capture.unlink(missing_ok=True)
            self.invoke("postgres" + "://fixture_role:" + VALUE + "@localhost", tool)
            for _ in range(100):
                if capture.exists() and capture.stat().st_size:
                    break
                time.sleep(0.02)
            self.assertEqual(capture.read_text(), expected)

    def test_registration(self):
        post = json.loads((HOOKS / "hooks.json").read_text())["hooks"]["PostToolUse"]
        matchers = [group["matcher"] for group in post for hook in group["hooks"]
                    if "hooks/credential_value_scrub.sh" in hook["command"]]
        self.assertEqual(len(matchers), 1)
        for tool in ("Bash", "Grep", "Task", "Agent", "WebFetch", "mcp__local__read"):
            self.assertIsNotNone(re.fullmatch(matchers[0], tool), tool)
        for tool in ("Edit", "Write", "Read"):
            self.assertIsNone(re.fullmatch(matchers[0], tool), tool)


if __name__ == "__main__":
    unittest.main()
