"""A candidate must not be able to close the sed s command and run `e`."""
import os
import subprocess
import tempfile

import catalog_eval as ce


def test_tilde_candidate_never_reaches_sed():
    marker = os.path.join(tempfile.mkdtemp(), "pwned")
    # closes the s command, then `e` hands the rest of the line to /bin/sh
    evil = f"a~x~g;e touch {marker} #|<REDACTED>"
    # positive control: the same script really executes under raw GNU sed
    pat, rep = ce.split_entry(evil)
    subprocess.run(["sed", "-E", f"s~{pat}~{rep}~g"], input=b"x\n", capture_output=True)
    assert os.path.exists(marker), "control failed: injection did not fire in raw sed"
    os.unlink(marker)

    result = ce.score([evil], "^$", [])
    assert result["valid"] is False
    assert not os.path.exists(marker)
    try:
        ce.sed_rule(pat, rep)
    except ValueError:
        pass
    else:
        raise AssertionError("sed_rule accepted a '~' candidate")


if __name__ == "__main__":
    test_tilde_candidate_never_reaches_sed()
    print("ok")
