"""Generate synthetic fixtures for #387 (fixed RNG seed; no real credentials).

Shapes come from documented token formats and from the hook tests
(test_value_scrub_catalog.py, test_value_scrub_poisoning.py, ...). Every value is
random from a seeded RNG. Output: JSONL rows {id, family, kind, text, secret?}.
Texts are single physical lines; a newline inside a transcript is the two
characters backslash + n, as in a JSONL transcript.

  gen_fixtures.py evolution <out.jsonl>   # set the evolution loop scores against
  gen_fixtures.py holdout   <out.jsonl>   # sealed set; must be outside the worktree
"""
from __future__ import annotations

import json
import random
import string
import sys
from pathlib import Path

UP, LO, DG = string.ascii_uppercase, string.ascii_lowercase, string.digits
AN = UP + LO + DG
AN_ = AN + "_-"
HEX = "0123456789abcdef"
B64 = AN + "+/"


class Gen:
    def __init__(self, seed: int):
        self.r = random.Random(seed)
        self.rows: list[dict] = []

    def s(self, alphabet: str, n: int) -> str:
        # Force mixed case + digit so shape discriminators (e.g. cmcp_) see a real token.
        body = [self.r.choice(alphabet) for _ in range(n)]
        if n >= 4 and set(alphabet) >= set(AN):
            body[:3] = [self.r.choice(UP), self.r.choice(LO), self.r.choice(DG)]
            self.r.shuffle(body)
        return "".join(body)

    def pos(self, family: str, text: str, secret: str):
        assert secret in text
        self.rows.append({"id": f"{family}#{len(self.rows)}", "family": family,
                          "kind": "pos", "text": text, "secret": secret})

    def neg(self, family: str, text: str):
        self.rows.append({"id": f"{family}#{len(self.rows)}", "family": family,
                          "kind": "neg", "text": text})


def evolution_contexts(tok: str) -> list[str]:
    return [tok, '{"stdout":"' + tok + '"}', "log line\\n" + tok, "found " + tok + " in output"]


def holdout_contexts(tok: str) -> list[str]:
    # Nested / double-escaped transcript forms and punctuation the evolution set lacks.
    return ['{\\"text\\":\\"' + tok + '\\"}', "row\\\\n" + tok, "`" + tok + "`.", "(" + tok + "),",
            "\\t" + tok]


PREFIX_TOKENS = [  # (family, prefix, alphabet, min_len) from PATTERNS / test_value_scrub_catalog.py
    ("anthropic", "sk-ant-api03-", AN_, 40), ("openrouter", "sk-or-v1-", AN_, 40),
    ("stripe_live", "sk_live_", AN, 24), ("stripe_rk", "rk_live_", AN, 24),
    ("tailscale", "tskey-auth-", AN_, 30), ("cf_user", "cfut_", AN_, 40), ("cf_account", "cfat_", AN, 40),
    ("gh_pat_classic", "ghp_", AN, 36), ("gh_server", "ghs_", AN, 36), ("gh_oauth", "gho_", AN, 36),
    ("gh_user", "ghu_", AN, 36), ("gh_refresh", "ghr_", AN, 36), ("gh_fine", "github_pat_", AN + "_", 82),
    ("openai_proj", "sk-proj-", AN_, 48), ("openai_legacy", "sk-", AN, 48), ("google", "AIza", AN_, 35),
    ("huggingface", "hf_", AN, 34), ("slack_bot", "xoxb-", AN + "-", 50), ("slack_user", "xoxp-", AN + "-", 60),
    ("slack_app", "xapp-", AN + "-", 60), ("slack_rotating", "xoxe.xoxp-", AN + "-", 60),
    ("cmcp", "cmcp_", AN_, 32),
]
DB = ["postgresql", "postgres", "mysql", "mongodb", "mongodb+srv", "redis", "amqp", "libsql"]
PEM_KINDS = ["", "RSA ", "EC ", "OPENSSH ", "DSA ", "ENCRYPTED "]


def known_positives(g: Gen, ctx, n: int):
    for fam, prefix, alpha, ln in PREFIX_TOKENS:
        for _ in range(n):
            # Google API keys are exactly AIza + 35; other families vary in length.
            v = g.s(alpha, ln if fam == "google" else ln + g.r.randint(0, 8))
            for c in ctx(prefix + v):
                g.pos(fam, c, v)
    for fam, prefix in (("aws_akia", "AKIA"), ("aws_asia", "ASIA")):
        for _ in range(n):
            v = g.s(UP + DG, 16)
            for c in ctx(prefix + v):
                g.pos(fam, c, v)
    for _ in range(n):
        v = g.s(UP + DG, 58)
        for c in ctx("AGE-SECRET-KEY-1" + v):
            g.pos("age", c, v)
        a, b, c3 = g.s(AN_, 36), g.s(AN_, 48), g.s(AN_, 43)
        for c in ctx("eyJ" + a + ".eyJ" + b + "." + c3):
            g.pos("jwt", c, b)
        d = g.s(AN_, 40)  # payload that is not a base64 JSON object (catalog's second JWT entry)
        for c in ctx("eyJ" + a + "." + d + "." + c3):
            g.pos("jwt_opaque_payload", c, d)
        hook = g.s(AN_, 68)
        for c in ctx(f"https://discord.com/api/webhooks/{g.s(DG, 18)}/{hook}"):
            g.pos("discord_webhook", c, hook)
        bot = g.r.choice("MNO") + g.s(AN_, 25) + "." + g.s(AN_, 6) + "." + g.s(AN_, 38)
        for c in ctx(bot):
            g.pos("discord_bot", c, bot[1:])
        tg = g.s(AN_, 33)
        for c in ctx(f"{g.s(DG, 10)}:AA{tg}"):
            g.pos("telegram", c, tg)
        bearer = g.s(AN + "._-", 40)
        for c in ctx("Authorization: Bearer " + bearer):
            g.pos("bearer", c, bearer)
        bearer = g.s(AN, 12) + "_" + g.s(AN, 27)  # underscore mid-value: partial redaction must not pass
        for c in ctx("Authorization: Bearer " + bearer):
            g.pos("bearer", c, bearer)
        pw = g.s(AN, 20) + "%2F" + g.s(AN, 4)
        for scheme in ("https", "http", "ftp"):
            for c in ctx(f"{scheme}://svc_{g.s(LO, 6)}:{pw}@host.invalid/x"):
                g.pos("http_basic", c, pw)
        ref = g.s(LO + DG, 20)
        for c in ctx(f"sb-{ref}-auth-token"):
            g.pos("supabase_cookie", c, ref)
    for scheme in DB:
        for _ in range(n):
            pw = g.s(AN + "!*-.", 24)
            user = "app_" + g.s(LO, 6)
            for sep in ("://", "::", "--", ":--"):
                sch = scheme if g.r.random() < 0.7 else scheme.upper()
                for c in ctx(f"{sch}{sep}{user}:{pw}@db.host.invalid:5432/app"):
                    g.pos("dsn_" + scheme + ("_url" if sep == "://" else "_basename"), c, pw)
    for kind in PEM_KINDS:
        for nl in ("\\n", "\\r\\n"):
            body = g.s(B64, 64)
            label = kind + "PRIVATE KEY-----"
            g.pos("pem", f"-----BEGIN {label}{nl}{body}{nl}{g.s(B64, 40)}={nl}-----END {label}", body)
    body = g.s(B64, 64)
    lines = ["-----BEGIN RSA PRIVATE KEY-----", "Proc-Type: 4,ENCRYPTED",
             "DEK-Info: AES-256-CBC," + g.s("0123456789ABCDEF", 32), "", body, "-----END RSA PRIVATE KEY-----"]
    g.pos("pem_encrypted", "\\n".join(lines), body)


ORDINARY = [  # test_value_scrub_catalog.py test_ordinary_source_and_configuration (non-secret)
    "type Props = { password: string; }", "login form: password: assistant",
    "const apiKey = process.env.OPENAI_API_KEY;", 'token = os.environ["SERVICE_TOKEN"]',
    "tokenizer_path=/models/llama/tokenizer.json", "secretName: my-app-tls-certificate",
    "self.secret_manager = SecretManagerClient(project)", "token = tokenizer.encode(sample_text)",
    "PASSWORD=********", 'token_type: "bearer_access_refresh"', "/etc/passwd: root:x:0:0:root:/root:/bin/bash",
    "keyboard=international-layout", "authority=service.internal.invalid", "CRED_KEYWORDS = STRONG_CRED_KEYWORDS + extra",
    "tool --auth-token-file /home/service/config.json", "the secret: ordinary words describe how to use it",
    "-----BEGIN RSA PRIVATE KEY-----", "api_key_env_name = api_key_env_values[0].strip()",
]


def evolution_negatives(g: Gen):
    for line in ORDINARY:
        g.neg("ordinary", line)
    g.neg("ordinary", "task-" + "abc4" * 12)
    for _ in range(6):
        g.neg("hex_digest", g.s(HEX, 64))
        g.neg("uuid", "-".join(g.s(HEX, k) for k in (8, 4, 4, 4, 12)))
        g.neg("base64_blob", g.s(AN, 60))
        g.neg("short_token", "sk-ant-" + g.s(AN, 12))
        g.neg("short_token", "ghp_" + g.s(AN, 20))
        g.neg("short_token", "AKIA" + g.s(UP + DG, 10))
        g.neg("cmcp_identifier", "cmcp_" + "_".join(g.s(LO, 6) for _ in range(4)))
        g.neg("word_glued", "risk-" + g.s(AN, 40))
        g.neg("word_glued", "self_hf_" + g.s(AN, 34))
        g.neg("dsn_no_password", f"postgres://db.host.invalid:5432/{g.s(LO, 8)}")
        g.neg("dsn_no_password", f"mongodb://app_{g.s(LO, 5)}@db.host.invalid/app")
        g.neg("backup_name", f"postgres--{g.s(LO, 8)}-2026-12-17.sql.gz")
        # Near misses today's catalog over-matches: port/path before an '@'.
        g.neg("url_port_at", f"https://registry.host.invalid:443/{g.s(LO, 6)}@1.{g.r.randint(0, 9)}.0")
        g.neg("url_port_at", f"redis://cache.host.invalid:6379/0?client={g.s(LO, 6)}@app")
        g.neg("bearer_prose", "uses Bearer authentication_scheme_" + g.s(LO, 10))
        g.neg("hf_identifier", "from transformers import hf_" + "AutoModelFor" + g.s(UP, 1) + g.s(LO, 24))
        g.neg("dotted_module", "M" + g.s(LO, 24) + "." + g.s(LO, 6) + "." + g.s(LO + "_", 30))


def holdout_rows(g: Gen):
    known_positives(g, holdout_contexts, 1)
    NEW = [("gitlab", "glpat-", AN_, 20), ("npm", "npm_", AN, 36), ("stripe_webhook", "whsec_", AN, 32),
           ("digitalocean", "dop_v1_", HEX, 64), ("shopify", "shpat_", HEX, 32), ("linear", "lin_api_", AN, 40),
           ("groq", "gsk_", AN, 52), ("pypi", "pypi-AgEIcHlwaS5vcmc", AN_, 60), ("doppler", "dp.st.", AN, 40)]
    for fam, prefix, alpha, ln in NEW:
        for _ in range(2):
            v = g.s(alpha, ln)
            for c in holdout_contexts(prefix + v)[:3]:
                g.pos("new_" + fam, c, v)
    for _ in range(2):
        a, b = g.s(AN_, 22), g.s(AN_, 43)
        g.pos("new_sendgrid", f"SG.{a}.{b}", b)
    for _ in range(4):  # near-miss negatives unlike the evolution set
        g.neg("nm_git_sha", "commit " + g.s(HEX, 40))
        g.neg("nm_semver_at", f"npm i @{g.s(LO, 5)}/pkg@{g.r.randint(1, 9)}.2.3")
        g.neg("nm_email_url", f"https://docs.host.invalid/{g.s(LO, 5)}:{g.s(LO, 5)}@mail.invalid")
        g.neg("nm_short_ghs", "ghs_" + g.s(AN, 12))
        g.neg("nm_sk_word", "flask-" + g.s(LO, 36))
        g.neg("nm_eyj_single", "eyJ" + g.s(AN, 30))
        g.neg("nm_ssh_port", "ssh -p" + g.s(DG, 4) + " host.invalid")
        g.neg("nm_dsn_template", "postgres://${DB_USER}:${DB_PASS}@${DB_HOST}/app")
        g.neg("nm_xox_word", "xoxo-" + g.s(LO, 6))
        g.neg("nm_bearer_var", 'Authorization: Bearer "$ACCESS_TOKEN"')
        g.neg("nm_age_pub", "age1" + g.s(LO + DG, 58))
        g.neg("nm_akia_lower", "AKIA" + g.s(LO, 16))


def main():
    mode, out = sys.argv[1], Path(sys.argv[2]).resolve()
    if mode == "holdout" and Path(__file__).resolve().parents[2] in out.parents:
        sys.exit("holdout output must be outside the worktree")
    g = Gen(387 if mode == "evolution" else 90387)
    if mode == "evolution":
        known_positives(g, evolution_contexts, 2)
        evolution_negatives(g)
    elif mode == "holdout":
        holdout_rows(g)
    else:
        sys.exit("mode: evolution | holdout")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(json.dumps(r) + "\n" for r in g.rows))
    pos = sum(r["kind"] == "pos" for r in g.rows)
    print(f"{mode}: {len(g.rows)} rows ({pos} pos, {len(g.rows) - pos} neg) -> {out.name}")


if __name__ == "__main__":
    main()
