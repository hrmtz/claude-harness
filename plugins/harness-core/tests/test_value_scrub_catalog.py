"""Regression controls for credential-shaped data in source files and large logs."""
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "hooks"))
from credential_shapes import iter_hits, scrub_text


class CatalogControls(unittest.TestCase):
    def test_ordinary_source_and_configuration(self):
        for line in (
            "type Props = { password: string; }",
            "login form: password: assistant",
            "const apiKey = process.env.OPENAI_API_KEY;",
            'token = os.environ["SERVICE_TOKEN"]',
            "API_TOKEN=" + "$" + "{API_TOKEN:-unset}",
            "tokenizer_path=/models/llama/tokenizer.json",
            "CREDENTIAL_PATH=/home/service/config.json",
            "secretName: my-app-tls-certificate",
            "self.secret_manager = SecretManagerClient(project)",
            "token = tokenizer.encode(sample_text)",
            "TOKEN_URL=https://service.invalid/catalog",
            "PASSWORD=********",
            "password=replace_me",
            'token_type: "bearer_access_refresh"',
            "password: ENC[" + "AES256_GCM,data:example,iv:example]",
            "/etc/passwd: root:x:0:0:root:/root:/bin/bash",
            "input_tokens: " + "9" * 18,
            "task-" + "abc4" * 12,
        ):
            with self.subTest(label=line.split()[0][:18]):
                self.assertFalse(list(iter_hits(line)), "unexpected credential match")

    def test_cli_values_and_yaml_child_keys(self):
        secret = "rV3k" * 7
        for option in ("--password", "--token", "--api-key"):
            for separator in ("=", " "):
                prefix = "tool " + option + separator
                out = scrub_text(prefix + secret)
                self.assertTrue(out.startswith(prefix))
                self.assertNotIn(secret, out)
                self.assertEqual(scrub_text(out), out)
        yaml = "secrets:\\n  a_long_settings_field: a public value"
        self.assertEqual(scrub_text(yaml), yaml)
        nested = "secrets:\\n  SERVICE_SECRET_TOKEN: " + secret
        self.assertTrue(scrub_text(nested).startswith("secrets:\\n  SERVICE_SECRET_TOKEN: "))
        self.assertNotIn(secret, scrub_text(nested))

    def test_linear_dense_assignments(self):
        sensitive = "rV3k" * 6
        for fragment in ("secret=", "api_key:"):
            raw = fragment * (1024 * 1024 // len(fragment)) + "\nSERVICE_TOKEN=" + sensitive
            start = time.monotonic()
            cleaned = scrub_text(raw)
            self.assertLess(time.monotonic() - start, 1.0)
            self.assertNotIn(sensitive, cleaned)


if __name__ == "__main__":
    unittest.main()
