#!/bin/bash
# Probe jq 1.7's acceptance of edge-case JSON (container only). For each input:
# validation rc of read_guard_input's jq, and the bytes jq -r gives for the command.
probe() {
    local rc out
    printf '%s' "$1" | jq -e -s 'length == 1 and (.[0] | type == "object")' >/dev/null 2>&1
    rc=$?
    out=$(printf '%s' "$1" | jq -r '.tool_input.command // empty' 2>/dev/null | od -An -tx1 | tr -s ' \n' ' ')
    printf '%-60s rc=%s cmd=%s\n' "$1" "$rc" "$out"
}
bom=$'\xef\xbb\xbf'
probe '{"tool_input":{"command":"\udc00 x"}}'
probe '{"tool_input":{"command":"\udfff"}}'
probe '{"tool_input":{"command":"a\udc00"}}'
probe '{"tool_input":{"command":"\ud800"}}'
probe '{"tool_input":{"command":"\ud800 x"}}'
probe '{"tool_input":{"command":"\ud800\u0041"}}'
probe '{"tool_input":{"command":"\ud800\ud800"}}'
probe '{"tool_input":{"command":"\udc00\ud800\udc00"}}'
probe '{"tool_input":{"command":"\\udc00"}}'
probe "${bom}{}"
probe "${bom}${bom}{}"
probe " ${bom}{}"
probe "${bom} {\"tool_input\":{\"command\":\"ls\"}}"
probe '{"tool_input":{"command":"ls"},"x":NaN}'
probe '{"x":nan}'
probe '{"x":-nan}'
probe '{"x":-NaN}'
probe '{"x":Infinity}'
probe '{"x":-Infinity}'
probe '{"x":infinity}'
probe '{"x":inf}'
probe '{"x":1e999}'
probe '{"x":01}'
probe '{"x":1.}'
probe '{"x":.5}'
probe '{"x":+1}'
probe '{"x":0x10}'
probe '{"x":1e}'
probe '{"x":true1}'
probe '{"x":"a\x01"}'
probe $'{"x":"a\x01"}'
probe $'{"x":"a\tb"}'
probe $'{"x":"a\nb"}'
probe '{"x":"\a"}'
probe '{"x":"\/"}'
probe '{"x":[1,]}'
probe '{"x":1,}'
probe '{"a":1,"a":2}'
probe '{"tool_input":{"command":"a"},"tool_input":{"command":"printenv"}}'
probe '/* c */ {}'
probe '{} # c'
probe $'\x00{}'
probe $'{}\x00'
probe '{"x":"'$'\xe9''"}'
probe '{"x":"'$'\xed\xa0\x80''"}'
probe '{"x":"'$'\xc0\xaf''"}'
probe '{"x":"'$'\xf4\x90\x80\x80''"}'
probe '{"x":"\u0000"}'
probe '{"tool_input":{"command":"a\u0000b"}}'
probe "{'x':1}"
probe '{x:1}'
probe '[{}]'
probe '{}[]'
probe '{} {}'
probe '{}   '
probe $'\n\n{}\n'
probe $'\r{}\r'
probe $'\f{}'
probe $'\v{}'
probe $'\xc2\xa0{}'
