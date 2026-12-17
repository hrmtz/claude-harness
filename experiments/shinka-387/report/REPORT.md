# #387 ShinkaEvolve PoC report

Run: `r2`, generations reached: 22, correct candidates: 5, distinct top candidates compared on holdout: 3.

Champion: **baseline** (generation 0).

| catalog | evo FN | evo FP | evo score | entries | regex chars | holdout known FN | holdout new FN | holdout FP |
|---|---|---|---|---|---|---|---|---|
| baseline | 0 | 30 | 969.7910 | 49 | 2642 | 0 | 56 | 4 |
| champion | 0 | 30 | 969.7910 | 49 | 2642 | 0 | 56 | 4 |
| best evolution candidate (not promoted) | 8 | 12 | 0.0000 | 49 | 3742 | 5 | 56 | 4 |

## baseline: failures by family

- evolution FN: {}
- evolution FP: {'bearer_prose': 6, 'dotted_module': 6, 'hf_identifier': 6, 'url_port_at': 12}
- holdout FN: {'new_digitalocean': 6, 'new_doppler': 6, 'new_gitlab': 6, 'new_groq': 6, 'new_linear': 6, 'new_npm': 6, 'new_pypi': 6, 'new_sendgrid': 2, 'new_shopify': 6, 'new_stripe_webhook': 6}
- holdout FP: {'nm_dsn_template': 4}

### baseline: per entry

FN = flagged by this entry but the value still leaks after redaction; sole = caught only by this entry (FN if it is removed).

| # | evo TP | evo FN | evo sole | evo FP | holdout TP | holdout FN | holdout sole | holdout FP | ERE (first 60 chars) |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `sk-ant-[a-zA-Z0-9_-]{20,}` |
| 1 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `sk-or-[a-zA-Z0-9_-]{20,}` |
| 2 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `sk_live_[a-zA-Z0-9]{20,}` |
| 3 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `tskey-[a-zA-Z0-9_-]{20,}` |
| 4 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `AKIA[0-9A-Z]{16}` |
| 5 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `cfut_[A-Za-z0-9_-]{20,}` |
| 6 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `cfat_[A-Za-z0-9]{20,}` |
| 7 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `ghp_[a-zA-Z0-9]{30,}` |
| 8 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `ghs_[a-zA-Z0-9]{30,}` |
| 9 | 4 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | `postgresql://[^:/@[:space:]]+:[^@[:space:]]+@` |
| 10 | 4 | 0 | 0 | 0 | 5 | 0 | 0 | 4 | `postgres://[^:/@[:space:]]+:[^@[:space:]]+@` |
| 11 | 8 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `mysql://[^:/@[:space:]]+:[^@[:space:]]+@` |
| 12 | 4 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | `mongodb://[^:/@[:space:]]+:[^@[:space:]]+@` |
| 13 | 4 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `mongodb\+srv://[^:/@[:space:]]+:[^@[:space:]]+@` |
| 14 | 4 | 0 | 0 | 6 | 5 | 0 | 0 | 0 | `redis://[^:/@[:space:]]+:[^@[:space:]]+@` |
| 15 | 4 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `amqp://[^:/@[:space:]]+:[^@[:space:]]+@` |
| 16 | 4 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `libsql://[^:/@[:space:]]+:[^@[:space:]]+@` |
| 17 | 8 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `eyJ[A-Za-z0-9_=-]{10,}\.eyJ[A-Za-z0-9_=-]{10,}\.[A-Za-z0-9_=` |
| 18 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `sb-[a-z0-9]{8,}-auth-token` |
| 19 | 8 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `cmcp_[a-zA-Z0-9_-]*[A-Z][a-zA-Z0-9_-]{10,}` |
| 20 | 8 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `cmcp_[a-zA-Z0-9_-]{10,}[A-Z][a-zA-Z0-9_-]*` |
| 21 | 12 | 0 | 0 | 0 | 10 | 0 | 0 | 0 | `postgresql[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@` |
| 22 | 24 | 0 | 0 | 0 | 15 | 0 | 0 | 0 | `postgres[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@` |
| 23 | 12 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | `mysql[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@` |
| 24 | 24 | 0 | 0 | 0 | 10 | 0 | 0 | 0 | `mongodb[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@` |
| 25 | 16 | 0 | 0 | 0 | 15 | 0 | 0 | 0 | `mongodb\+srv[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@` |
| 26 | 12 | 0 | 0 | 0 | 15 | 0 | 0 | 0 | `redis[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@` |
| 27 | 16 | 0 | 0 | 0 | 10 | 0 | 0 | 0 | `amqp[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@` |
| 28 | 16 | 0 | 0 | 0 | 10 | 0 | 0 | 0 | `libsql[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@` |
| 29 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])sk-proj-[A-Za-z0-9_-]{20,}` |
| 30 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])sk-[A-Za-z0-9]{32,}` |
| 31 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `AIza[A-Za-z0-9_-]{35}` |
| 32 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `github_pat_[A-Za-z0-9_]{50,}` |
| 33 | 16 | 0 | 16 | 0 | 10 | 0 | 10 | 0 | `(gh[ou]_)[A-Za-z0-9]{30,}` |
| 34 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `ghr_[A-Za-z0-9]{36,}` |
| 35 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `ASIA[0-9A-Z]{16}` |
| 36 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `rk_live_[A-Za-z0-9]{20,}` |
| 37 | 8 | 0 | 8 | 6 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])hf_[A-Za-z0-9]{30,}` |
| 38 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `AGE-SECRET-KEY-1[0-9A-Z]{50,}` |
| 39 | 32 | 0 | 32 | 0 | 20 | 0 | 20 | 0 | `(xoxe[.-](xox[bp]-\|xapp-)?\|xox[abposr]-\|xapp-\|xwfp-)[A-Za-z0` |
| 40 | 16 | 0 | 8 | 0 | 10 | 0 | 5 | 0 | `eyJ[A-Za-z0-9_=-]{10,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_=-]{1` |
| 41 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(https?://(ptb\.\|canary\.)?discord(app)?\.com/api/webhooks/[` |
| 42 | 8 | 0 | 8 | 6 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])[MNO][A-Za-z0-9_-]{22,27}\.[A-Za-z` |
| 43 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])[0-9]{6,12}:AA[A-Za-z0-9_-]{33,}` |
| 44 | 16 | 0 | 16 | 6 | 10 | 0 | 10 | 0 | `([Bb][Ee][Aa][Rr][Ee][Rr]([[:blank:]]\|\\+t)+)[A-Za-z0-9_.+/=` |
| 45 | 24 | 0 | 24 | 6 | 15 | 0 | 15 | 0 | `(([Hh][Tt][Tt][Pp][Ss]?\|[Ff][Tt][Pp])://[^:/@[:space:]<>"]+:` |
| 46 | 64 | 0 | 28 | 6 | 40 | 0 | 10 | 4 | `([Pp][Oo][Ss][Tt][Gg][Rr][Ee][Ss]([Qq][Ll])?\|[Mm][Yy][Ss][Qq` |
| 47 | 192 | 0 | 60 | 0 | 120 | 0 | 35 | 0 | `([Pp][Oo][Ss][Tt][Gg][Rr][Ee][Ss]([Qq][Ll])?\|[Mm][Yy][Ss][Qq` |
| 48 | 13 | 0 | 13 | 0 | 13 | 0 | 13 | 0 | `-----BEGIN (RSA \|EC \|OPENSSH \|DSA \|ENCRYPTED )?PRIVATE KEY--` |
| none | | 0 | | | | 56 | | | FN no entry flags: evo {}, holdout {'new_digitalocean': 6, 'new_doppler': 6, 'new_gitlab': 6, 'new_groq': 6, 'new_linear': 6, 'new_npm': 6, 'new_pypi': 6, 'new_sendgrid': 2, 'new_shopify': 6, 'new_stripe_webhook': 6} |

## champion: failures by family

- evolution FN: {}
- evolution FP: {'bearer_prose': 6, 'dotted_module': 6, 'hf_identifier': 6, 'url_port_at': 12}
- holdout FN: {'new_digitalocean': 6, 'new_doppler': 6, 'new_gitlab': 6, 'new_groq': 6, 'new_linear': 6, 'new_npm': 6, 'new_pypi': 6, 'new_sendgrid': 2, 'new_shopify': 6, 'new_stripe_webhook': 6}
- holdout FP: {'nm_dsn_template': 4}

### champion: per entry

FN = flagged by this entry but the value still leaks after redaction; sole = caught only by this entry (FN if it is removed).

| # | evo TP | evo FN | evo sole | evo FP | holdout TP | holdout FN | holdout sole | holdout FP | ERE (first 60 chars) |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `sk-ant-[a-zA-Z0-9_-]{20,}` |
| 1 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `sk-or-[a-zA-Z0-9_-]{20,}` |
| 2 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `sk_live_[a-zA-Z0-9]{20,}` |
| 3 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `tskey-[a-zA-Z0-9_-]{20,}` |
| 4 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `AKIA[0-9A-Z]{16}` |
| 5 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `cfut_[A-Za-z0-9_-]{20,}` |
| 6 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `cfat_[A-Za-z0-9]{20,}` |
| 7 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `ghp_[a-zA-Z0-9]{30,}` |
| 8 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `ghs_[a-zA-Z0-9]{30,}` |
| 9 | 4 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | `postgresql://[^:/@[:space:]]+:[^@[:space:]]+@` |
| 10 | 4 | 0 | 0 | 0 | 5 | 0 | 0 | 4 | `postgres://[^:/@[:space:]]+:[^@[:space:]]+@` |
| 11 | 8 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `mysql://[^:/@[:space:]]+:[^@[:space:]]+@` |
| 12 | 4 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | `mongodb://[^:/@[:space:]]+:[^@[:space:]]+@` |
| 13 | 4 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `mongodb\+srv://[^:/@[:space:]]+:[^@[:space:]]+@` |
| 14 | 4 | 0 | 0 | 6 | 5 | 0 | 0 | 0 | `redis://[^:/@[:space:]]+:[^@[:space:]]+@` |
| 15 | 4 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `amqp://[^:/@[:space:]]+:[^@[:space:]]+@` |
| 16 | 4 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `libsql://[^:/@[:space:]]+:[^@[:space:]]+@` |
| 17 | 8 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `eyJ[A-Za-z0-9_=-]{10,}\.eyJ[A-Za-z0-9_=-]{10,}\.[A-Za-z0-9_=` |
| 18 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `sb-[a-z0-9]{8,}-auth-token` |
| 19 | 8 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `cmcp_[a-zA-Z0-9_-]*[A-Z][a-zA-Z0-9_-]{10,}` |
| 20 | 8 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `cmcp_[a-zA-Z0-9_-]{10,}[A-Z][a-zA-Z0-9_-]*` |
| 21 | 12 | 0 | 0 | 0 | 10 | 0 | 0 | 0 | `postgresql[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@` |
| 22 | 24 | 0 | 0 | 0 | 15 | 0 | 0 | 0 | `postgres[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@` |
| 23 | 12 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | `mysql[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@` |
| 24 | 24 | 0 | 0 | 0 | 10 | 0 | 0 | 0 | `mongodb[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@` |
| 25 | 16 | 0 | 0 | 0 | 15 | 0 | 0 | 0 | `mongodb\+srv[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@` |
| 26 | 12 | 0 | 0 | 0 | 15 | 0 | 0 | 0 | `redis[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@` |
| 27 | 16 | 0 | 0 | 0 | 10 | 0 | 0 | 0 | `amqp[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@` |
| 28 | 16 | 0 | 0 | 0 | 10 | 0 | 0 | 0 | `libsql[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@` |
| 29 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])sk-proj-[A-Za-z0-9_-]{20,}` |
| 30 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])sk-[A-Za-z0-9]{32,}` |
| 31 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `AIza[A-Za-z0-9_-]{35}` |
| 32 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `github_pat_[A-Za-z0-9_]{50,}` |
| 33 | 16 | 0 | 16 | 0 | 10 | 0 | 10 | 0 | `(gh[ou]_)[A-Za-z0-9]{30,}` |
| 34 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `ghr_[A-Za-z0-9]{36,}` |
| 35 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `ASIA[0-9A-Z]{16}` |
| 36 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `rk_live_[A-Za-z0-9]{20,}` |
| 37 | 8 | 0 | 8 | 6 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])hf_[A-Za-z0-9]{30,}` |
| 38 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `AGE-SECRET-KEY-1[0-9A-Z]{50,}` |
| 39 | 32 | 0 | 32 | 0 | 20 | 0 | 20 | 0 | `(xoxe[.-](xox[bp]-\|xapp-)?\|xox[abposr]-\|xapp-\|xwfp-)[A-Za-z0` |
| 40 | 16 | 0 | 8 | 0 | 10 | 0 | 5 | 0 | `eyJ[A-Za-z0-9_=-]{10,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_=-]{1` |
| 41 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(https?://(ptb\.\|canary\.)?discord(app)?\.com/api/webhooks/[` |
| 42 | 8 | 0 | 8 | 6 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])[MNO][A-Za-z0-9_-]{22,27}\.[A-Za-z` |
| 43 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])[0-9]{6,12}:AA[A-Za-z0-9_-]{33,}` |
| 44 | 16 | 0 | 16 | 6 | 10 | 0 | 10 | 0 | `([Bb][Ee][Aa][Rr][Ee][Rr]([[:blank:]]\|\\+t)+)[A-Za-z0-9_.+/=` |
| 45 | 24 | 0 | 24 | 6 | 15 | 0 | 15 | 0 | `(([Hh][Tt][Tt][Pp][Ss]?\|[Ff][Tt][Pp])://[^:/@[:space:]<>"]+:` |
| 46 | 64 | 0 | 28 | 6 | 40 | 0 | 10 | 4 | `([Pp][Oo][Ss][Tt][Gg][Rr][Ee][Ss]([Qq][Ll])?\|[Mm][Yy][Ss][Qq` |
| 47 | 192 | 0 | 60 | 0 | 120 | 0 | 35 | 0 | `([Pp][Oo][Ss][Tt][Gg][Rr][Ee][Ss]([Qq][Ll])?\|[Mm][Yy][Ss][Qq` |
| 48 | 13 | 0 | 13 | 0 | 13 | 0 | 13 | 0 | `-----BEGIN (RSA \|EC \|OPENSSH \|DSA \|ENCRYPTED )?PRIVATE KEY--` |
| none | | 0 | | | | 56 | | | FN no entry flags: evo {}, holdout {'new_digitalocean': 6, 'new_doppler': 6, 'new_gitlab': 6, 'new_groq': 6, 'new_linear': 6, 'new_npm': 6, 'new_pypi': 6, 'new_sendgrid': 2, 'new_shopify': 6, 'new_stripe_webhook': 6} |

## best evolution candidate (not promoted): failures by family

- evolution FN: {'bearer': 8}
- evolution FP: {'dotted_module': 6, 'hf_identifier': 6}
- holdout FN: {'bearer': 5, 'new_digitalocean': 6, 'new_doppler': 6, 'new_gitlab': 6, 'new_groq': 6, 'new_linear': 6, 'new_npm': 6, 'new_pypi': 6, 'new_sendgrid': 2, 'new_shopify': 6, 'new_stripe_webhook': 6}
- holdout FP: {'nm_dsn_template': 4}

### best evolution candidate (not promoted): per entry

FN = flagged by this entry but the value still leaks after redaction; sole = caught only by this entry (FN if it is removed).

| # | evo TP | evo FN | evo sole | evo FP | holdout TP | holdout FN | holdout sole | holdout FP | ERE (first 60 chars) |
|---|---|---|---|---|---|---|---|---|---|
| 0 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])sk-ant-[a-zA-Z0-9_-]{20,}` |
| 1 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])sk-or-[a-zA-Z0-9_-]{20,}` |
| 2 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])sk_live_[a-zA-Z0-9]{20,}` |
| 3 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])tskey-[a-zA-Z0-9_-]{20,}` |
| 4 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])AKIA[0-9A-Z]{16}` |
| 5 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])cfut_[A-Za-z0-9_-]{20,}` |
| 6 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])cfat_[A-Za-z0-9]{20,}` |
| 7 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])ghp_[a-zA-Z0-9]{30,}` |
| 8 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])ghs_[a-zA-Z0-9]{30,}` |
| 9 | 4 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])postgresql://[^:/@[:space:]<>"]+:[` |
| 10 | 4 | 0 | 0 | 0 | 5 | 0 | 0 | 4 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])postgres://[^:/@[:space:]<>"]+:[^@` |
| 11 | 8 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])mysql://[^:/@[:space:]<>"]+:[^@/[:` |
| 12 | 4 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])mongodb://[^:/@[:space:]<>"]+:[^@/` |
| 13 | 4 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])mongodb\+srv://[^:/@[:space:]<>"]+` |
| 14 | 4 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])redis://[^:/@[:space:]<>"]+:[^@/[:` |
| 15 | 4 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])amqp://[^:/@[:space:]<>"]+:[^@/[:s` |
| 16 | 4 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])libsql://[^:/@[:space:]<>"]+:[^@/[` |
| 17 | 8 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])eyJ[A-Za-z0-9_=-]{10,}\.eyJ[A-Za-z` |
| 18 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])sb-[a-z0-9]{8,}-auth-token` |
| 19 | 8 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])cmcp_[a-zA-Z0-9_-]*[A-Z][a-zA-Z0-9` |
| 20 | 8 | 0 | 0 | 0 | 5 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])cmcp_[a-zA-Z0-9_-]{10,}[A-Z][a-zA-` |
| 21 | 12 | 0 | 0 | 0 | 10 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])postgresql[-:_]{2,3}[^:/@[:space:]` |
| 22 | 24 | 0 | 0 | 0 | 15 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])postgres[-:_]{2,3}[^:/@[:space:]<>` |
| 23 | 12 | 0 | 0 | 0 | 0 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])mysql[-:_]{2,3}[^:/@[:space:]<>"]+` |
| 24 | 24 | 0 | 0 | 0 | 10 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])mongodb[-:_]{2,3}[^:/@[:space:]<>"` |
| 25 | 16 | 0 | 0 | 0 | 15 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])mongodb\+srv[-:_]{2,3}[^:/@[:space` |
| 26 | 12 | 0 | 0 | 0 | 15 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])redis[-:_]{2,3}[^:/@[:space:]<>"]+` |
| 27 | 16 | 0 | 0 | 0 | 10 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])amqp[-:_]{2,3}[^:/@[:space:]<>"]+:` |
| 28 | 16 | 0 | 0 | 0 | 10 | 0 | 0 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])libsql[-:_]{2,3}[^:/@[:space:]<>"]` |
| 29 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])sk-proj-[A-Za-z0-9_-]{20,}` |
| 30 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])sk-[A-Za-z0-9]{32,}` |
| 31 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])AIza[A-Za-z0-9_-]{35}` |
| 32 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])github_pat_[A-Za-z0-9_]{50,}` |
| 33 | 16 | 0 | 16 | 0 | 10 | 0 | 10 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])(gh[ou]_)[A-Za-z0-9]{30,}` |
| 34 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])ghr_[A-Za-z0-9]{36,}` |
| 35 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])ASIA[0-9A-Z]{16}` |
| 36 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])rk_live_[A-Za-z0-9]{20,}` |
| 37 | 8 | 0 | 8 | 6 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])hf_[A-Za-z0-9]{34}` |
| 38 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])AGE-SECRET-KEY-1[0-9A-Z]{50,}` |
| 39 | 32 | 0 | 32 | 0 | 20 | 0 | 20 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])(xoxe[.-](xox[bp]-\|xapp-)?\|xox[abp` |
| 40 | 16 | 0 | 8 | 0 | 10 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])eyJ[A-Za-z0-9_=-]{10,}\.[A-Za-z0-9` |
| 41 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])(https?://(ptb\.\|canary\.)?discord` |
| 42 | 8 | 0 | 8 | 6 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])[MNO][A-Za-z0-9_-]{22,27}\.[A-Za-z` |
| 43 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `(^\|[^a-zA-Z0-9_]\|\\+[nrt])[0-9]{6,12}:AA[A-Za-z0-9_-]{33,}` |
| 44 | 8 | 0 | 8 | 0 | 5 | 0 | 5 | 0 | `([Bb][Ee][Aa][Rr][Ee][Rr]([[:blank:]]\|\\+t)+)[A-Za-z0-9.+/=-` |
| 45 | 24 | 0 | 24 | 0 | 15 | 0 | 15 | 0 | `([Hh][Tt][Tt][Pp][Ss]?\|[Ff][Tt][Pp])://[^:/@[:space:]<>"]+:[` |
| 46 | 64 | 0 | 28 | 0 | 40 | 0 | 10 | 4 | `([Pp][Oo][Ss][Tt][Gg][Rr][Ee][Ss]([Qq][Ll])?\|[Mm][Yy][Ss][Qq` |
| 47 | 192 | 0 | 60 | 0 | 120 | 0 | 35 | 0 | `([Pp][Oo][Ss][Tt][Gg][Rr][Ee][Ss]([Qq][Ll])?\|[Mm][Yy][Ss][Qq` |
| 48 | 13 | 0 | 13 | 0 | 13 | 0 | 13 | 0 | `-----BEGIN (RSA \|EC \|OPENSSH \|DSA \|ENCRYPTED )?PRIVATE KEY--` |
| none | | 8 | | | | 61 | | | FN no entry flags: evo {'bearer': 8}, holdout {'bearer': 5, 'new_digitalocean': 6, 'new_doppler': 6, 'new_gitlab': 6, 'new_groq': 6, 'new_linear': 6, 'new_npm': 6, 'new_pypi': 6, 'new_sendgrid': 2, 'new_shopify': 6, 'new_stripe_webhook': 6} |

## Pairwise history

```
{"event": "start", "champion": "baseline", "holdout_axes": {"known_fn": 0, "new_fn": 56, "fp": 4}}
{"event": "reject", "candidate": "bd82482b-e537-4b79-8578-7504602d05d2", "generation": 12, "evolution_score": 987.7276961141027, "candidate_axes": {"known_fn": 5, "new_fn": 56, "fp": 4}, "champion_axes": {"known_fn": 0, "new_fn": 56, "fp": 4}, "against": "baseline"}
{"event": "reject", "candidate": "8de935a3-a735-4f44-83dc-00d1d225c244", "generation": 11, "evolution_score": 975.8102414519527, "candidate_axes": {"known_fn": 5, "new_fn": 56, "fp": 4}, "champion_axes": {"known_fn": 0, "new_fn": 56, "fp": 4}, "against": "baseline"}
{"event": "reject", "candidate": "0dc08ff1-e4cd-4f0c-9af3-b1604ff3b3ce", "generation": 1, "evolution_score": 969.7893905904641, "candidate_axes": {"known_fn": 0, "new_fn": 56, "fp": 4}, "champion_axes": {"known_fn": 0, "new_fn": 56, "fp": 4}, "against": "baseline"}
```

Proposed change: `proposed.diff` (expanded Python form; translate to the bash array in a separate, reviewed PR). Not applied to any live hook.

## Run notes (r2)

- Backend: supernova `qwen3.8-flash-next` (local llama-server, `ssh -L`), $0, gpu-lock taken 13:26 JST, released after the run.
- Budget: 30 proposals; stop rule 10 generations without a new best. Stopped at generation 22 (best at gen 12).
- Per generation (run-time evaluator): gen 0/1 correct at baseline level; gens 2-10, 14-22 failed the FN gate or did not parse (gens 4, 6, 13, 19, 20 produced no evaluable program); gen 11 975.81, gen 12 987.73.
- r1 was stopped after gen 1: the model wrote `*[...]` unpacking, which the literal-only parser rejects. The task prompt now says "string literals only" (05e9602); r2 used the same budget.
- Stop-rule bug: the in-process watcher counted only correct generations, so it did not fire at gen 10 (no new best since gen 0). Under the intended rule the run would have stopped there with baseline as champion. A fixed watcher (98138fb) was attached externally and stopped the run at gen 22. Review then found that a proposal with no evaluable program leaves no `programs` row at all (gens 4, 6, 13, 19, 20 exist only in `attempt_log`). `stall_state()` now takes the last generation from both tables; `test_stall.py` covers it. Against r2 it gives best gen 12, last gen 22, the same stop.
- Evaluator fix after the run: the run scored a positive as caught when the whole secret no longer appeared. The gen 12 candidate dropped `_` from the Bearer value class, so a token with `_` was only partly redacted and its tail stayed visible. Now any 8-character run of the secret left behind counts as FN. The same check exposed a fixture shape bug: Google API keys were generated 35-43 characters long, but real keys have exactly 35 after `AIza`. The fixtures now use exactly 35, and a Bearer case with `_` mid-value was added. All tables above are rescored with the fixed evaluator and fixtures. Controls still pass: baseline 969.79101408, FN 0, FP 30.
- Per-entry tables: TP / FN / sole / FP per entry on both sets, plus a `none` row for FNs no entry flags. FN = flagged but the value still leaks after redaction; sole = caught only by this entry (FN if it is removed).
- Outcome: **baseline stays champion.** After the fix, the best evolution candidate has evolution FN 8 (bearer) and holdout known-family FN 5. Its FP reduction (30 to 12) comes from excluding `/` in URL passwords and requiring a word boundary on every provider prefix. That is a lead for a hand-written change, not a candidate (`best_candidate.diff`). `proposed.diff` is empty.
- No candidate learned any of the 10 new holdout families; the evolution feedback never mentions them, so this run could not reward that.
