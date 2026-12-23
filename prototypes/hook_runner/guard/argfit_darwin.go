package guard

// macOS has no per-string limit; argv plus envp share ARG_MAX (kern.argmax).
var argMaxStrlen = 0

func argMaxTotal() int { return 1 << 20 }
