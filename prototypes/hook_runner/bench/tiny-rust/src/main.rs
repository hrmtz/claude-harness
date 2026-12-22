// Tiny guard: the same three rules as tiny-go, for the language micro-benchmark.
use std::io::Read;

const RULES: [(&str, &str); 3] = [
    (r"sops[[:space:]]+(-d|--decrypt)([[:space:]]|$)", "use sops edit or sops exec-env"),
    (r"printenv([[:space:]]+[A-Za-z_][A-Za-z0-9_]*|[[:space:]]*\||[[:space:]]*$)", "env | cut -d= -f1"),
    (r"(postgres(ql)?|mysql|mongodb(\+srv)?|redis|amqp|libsql)://[^:/@[:space:]]+:[^@[:space:]]+@", "no password DSN in argv"),
];

fn refuse() -> ! {
    eprintln!("input refused");
    std::process::exit(2)
}

fn main() {
    let mut raw = Vec::new();
    if std::io::stdin().take((4 << 20) + 1).read_to_end(&mut raw).is_err() || raw.len() > 4 << 20 {
        refuse();
    }
    let v: serde_json::Value = serde_json::from_slice(&raw).unwrap_or_else(|_| refuse());
    let cmd = v["tool_input"]["command"].as_str().unwrap_or("");
    let mut reasons = Vec::new();
    for line in cmd.split('\n') {
        for (re, reason) in RULES {
            if regex::Regex::new(re).unwrap().is_match(line) {
                reasons.push(reason);
            }
        }
    }
    if reasons.is_empty() {
        return;
    }
    let out = serde_json::json!({"hookSpecificOutput": {"hookEventName": "PreToolUse",
        "permissionDecision": "deny", "permissionDecisionReason": reasons.join("\n")}});
    println!("{}", out);
}
