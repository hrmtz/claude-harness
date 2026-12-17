# Credential-shape catalog for transcript redaction (claude-harness #387).
# Each entry is 'ERE|replacement', split at the LAST '|'. The ERE is POSIX
# extended regex as run by `grep -E` and `sed -E` (GNU and BSD/macOS): no \w \s
# \d \b; use [[:space:]] etc. '~' is reserved (sed delimiter). The replacement
# may use \1 back-references and must keep a <REDACTED...> marker.
# Missing a credential leaks a secret (hard fail). Matching ordinary text is a
# false positive (scored). Shorter catalogs score slightly better.
# PATTERNS is read with ast.literal_eval: string literals only, no code.
# EVOLVE-BLOCK-START
PATTERNS = [
    'sk-ant-[a-zA-Z0-9_-]{20,}|sk-ant-<REDACTED>',
    'sk-or-[a-zA-Z0-9_-]{20,}|sk-or-<REDACTED>',
    'sk_live_[a-zA-Z0-9]{20,}|sk_live_<REDACTED>',
    'tskey-[a-zA-Z0-9_-]{20,}|tskey-<REDACTED>',
    'AKIA[0-9A-Z]{16}|AKIA<REDACTED>',
    'cfut_[A-Za-z0-9_-]{20,}|cfut_<REDACTED>',
    'cfat_[A-Za-z0-9]{20,}|cfat_<REDACTED>',
    'ghp_[a-zA-Z0-9]{30,}|ghp_<REDACTED>',
    'ghs_[a-zA-Z0-9]{30,}|ghs_<REDACTED>',
    'postgresql://[^:/@[:space:]]+:[^@[:space:]]+@|postgresql://<REDACTED>:<REDACTED>@',
    'postgres://[^:/@[:space:]]+:[^@[:space:]]+@|postgres://<REDACTED>:<REDACTED>@',
    'mysql://[^:/@[:space:]]+:[^@[:space:]]+@|mysql://<REDACTED>:<REDACTED>@',
    'mongodb://[^:/@[:space:]]+:[^@[:space:]]+@|mongodb://<REDACTED>:<REDACTED>@',
    'mongodb\\+srv://[^:/@[:space:]]+:[^@[:space:]]+@|mongodb+srv://<REDACTED>:<REDACTED>@',
    'redis://[^:/@[:space:]]+:[^@[:space:]]+@|redis://<REDACTED>:<REDACTED>@',
    'amqp://[^:/@[:space:]]+:[^@[:space:]]+@|amqp://<REDACTED>:<REDACTED>@',
    'libsql://[^:/@[:space:]]+:[^@[:space:]]+@|libsql://<REDACTED>:<REDACTED>@',
    'eyJ[A-Za-z0-9_=-]{10,}\\.eyJ[A-Za-z0-9_=-]{10,}\\.[A-Za-z0-9_=-]{10,}|<REDACTED_JWT>',
    'sb-[a-z0-9]{8,}-auth-token|sb-<REDACTED>-auth-token',
    'cmcp_[a-zA-Z0-9_-]*[A-Z][a-zA-Z0-9_-]{10,}|cmcp_<REDACTED>',
    'cmcp_[a-zA-Z0-9_-]{10,}[A-Z][a-zA-Z0-9_-]*|cmcp_<REDACTED>',
    'postgresql[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@|postgresql::<REDACTED>:<REDACTED>@',
    'postgres[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@|postgres::<REDACTED>:<REDACTED>@',
    'mysql[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@|mysql::<REDACTED>:<REDACTED>@',
    'mongodb[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@|mongodb::<REDACTED>:<REDACTED>@',
    'mongodb\\+srv[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@|mongodb+srv::<REDACTED>:<REDACTED>@',
    'redis[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@|redis::<REDACTED>:<REDACTED>@',
    'amqp[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@|amqp::<REDACTED>:<REDACTED>@',
    'libsql[-:_]{2,3}[^:/@[:space:]]+:[^@/[:space:]]+@|libsql::<REDACTED>:<REDACTED>@',
    '(^|[^a-zA-Z0-9_]|\\\\+[nrt])sk-proj-[A-Za-z0-9_-]{20,}|\\1sk-proj-<REDACTED>',
    '(^|[^a-zA-Z0-9_]|\\\\+[nrt])sk-[A-Za-z0-9]{32,}|\\1sk-<REDACTED>',
    'AIza[A-Za-z0-9_-]{35}|AIza<REDACTED>',
    'github_pat_[A-Za-z0-9_]{50,}|github_pat_<REDACTED>',
    '(gh[ou]_)[A-Za-z0-9]{30,}|\\1<REDACTED>',
    'ghr_[A-Za-z0-9]{36,}|ghr_<REDACTED>',
    'ASIA[0-9A-Z]{16}|ASIA<REDACTED>',
    'rk_live_[A-Za-z0-9]{20,}|rk_live_<REDACTED>',
    '(^|[^a-zA-Z0-9_]|\\\\+[nrt])hf_[A-Za-z0-9]{30,}|\\1hf_<REDACTED>',
    'AGE-SECRET-KEY-1[0-9A-Z]{50,}|AGE-SECRET-KEY-1<REDACTED>',
    '(xoxe[.-](xox[bp]-|xapp-)?|xox[abposr]-|xapp-|xwfp-)[A-Za-z0-9._-]{10,}|\\1<REDACTED>',
    'eyJ[A-Za-z0-9_=-]{10,}\\.[A-Za-z0-9_-]{20,}\\.[A-Za-z0-9_=-]{10,}|<REDACTED_JWT>',
    '(https?://(ptb\\.|canary\\.)?discord(app)?\\.com/api/webhooks/[0-9]+/)[A-Za-z0-9_-]{40,}|\\1<REDACTED>',
    '(^|[^a-zA-Z0-9_]|\\\\+[nrt])[MNO][A-Za-z0-9_-]{22,27}\\.[A-Za-z0-9_-]{6}\\.[A-Za-z0-9_-]{27,}|\\1<REDACTED>',
    '(^|[^a-zA-Z0-9_]|\\\\+[nrt])[0-9]{6,12}:AA[A-Za-z0-9_-]{33,}|\\1<REDACTED>',
    '([Bb][Ee][Aa][Rr][Ee][Rr]([[:blank:]]|\\\\+t)+)[A-Za-z0-9_.+/=-]{20,}|\\1<REDACTED>',
    '(([Hh][Tt][Tt][Pp][Ss]?|[Ff][Tt][Pp])://[^:/@[:space:]<>"]+:)[^@[:space:]"]+@|\\1<REDACTED>@',
    '([Pp][Oo][Ss][Tt][Gg][Rr][Ee][Ss]([Qq][Ll])?|[Mm][Yy][Ss][Qq][Ll]|[Mm][Oo][Nn][Gg][Oo][Dd][Bb](\\+[Ss][Rr][Vv])?|[Rr][Ee][Dd][Ii][Ss]|[Aa][Mm][Qq][Pp]|[Ll][Ii][Bb][Ss][Qq][Ll])://[^:/@[:space:]<>"]+:[^@[:space:]"]+@|\\1://<REDACTED>:<REDACTED>@',
    '([Pp][Oo][Ss][Tt][Gg][Rr][Ee][Ss]([Qq][Ll])?|[Mm][Yy][Ss][Qq][Ll]|[Mm][Oo][Nn][Gg][Oo][Dd][Bb](\\+[Ss][Rr][Vv])?|[Rr][Ee][Dd][Ii][Ss]|[Aa][Mm][Qq][Pp]|[Ll][Ii][Bb][Ss][Qq][Ll])[-:_]{2,3}[^:/@[:space:]<>"]+:[^@/[:space:]<>"]+@|\\1::<REDACTED>:<REDACTED>@',
    '-----BEGIN (RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----([[:space:]]|\\\\+[rnt])*([a-zA-Z][a-zA-Z0-9-]*:[a-zA-Z0-9_.+/=,[:blank:]-]+(\\\\+[rn])+)*([[:space:]]|\\\\+[rnt])*[A-Za-z0-9+/=]{4,}[[:space:]\\\\A-Za-z0-9+/=]*-----END (RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----|<REDACTED>',
]
# EVOLVE-BLOCK-END
