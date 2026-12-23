'use strict';

// Syntax only. Acorn parses data on stdin, including stored helper source.
// Project a single straight-line exec_command onto its literal cmd/workdir.
// Unknown bindings, dynamic expressions and ambiguous calls are exclusions.
const {parse} = require('acorn');
const syntax = {ecmaVersion: 'latest', allowAwaitOutsideFunction: true};
const id = (x, s) => x?.type === 'Identifier' && x.name === s;
const member = (x, a, b) => x?.type === 'MemberExpression' && !x.computed &&
    id(x.object, a) && id(x.property, b);
const call = (x, s) => x?.type === 'CallExpression' && id(x.callee, s);
const unknown = Symbol('unsupported');
const reference = Symbol('stored helper');
function check(ok) { if (!ok) throw unknown; }
function string(x) { check(typeof x === 'string' && x.length <= 8 * 1024 * 1024); return x; }
function key(x) { check(x?.type === 'Literal'); return string(x.value); }
function children(node, visit) {
    if (!node || typeof node !== 'object') return;
    if (node.type) visit(node);
    for (const v of Object.values(node)) children(v, visit);
}

function literal(x, vars, saved) {
    check(x);
    const get = v => literal(v, vars, saved);
    if (x.type === 'Literal' && ['string', 'number', 'boolean'].includes(typeof x.value)) return x.value;
    if (x.type === 'Identifier' && vars.has(x.name)) return vars.get(x.name);
    if (call(x, 'load') && x.arguments.length === 1) {
        const k = key(x.arguments[0]);
        check(saved.has(k));
        return saved.get(k);
    }
    if (x.type === 'TemplateLiteral' || (x.type === 'TaggedTemplateExpression' &&
            member(x.tag, 'String', 'raw'))) {
        const t = x.quasi || x;
        let result = '';
        for (const [i, part] of t.quasis.entries()) {
            if (i) result += string(get(t.expressions[i - 1]));
            result = string(result + string(part.value[x.quasi ? 'raw' : 'cooked']));
        }
        return result;
    }
    if (x.type === 'BinaryExpression' && x.operator === '+')
        return string(string(get(x.left)) + string(get(x.right)));
    if (x.type === 'LogicalExpression' && x.operator === '||')
        return string(get(x.left)) || get(x.right);
    if (x.type === 'CallExpression' && member(x.callee, 'JSON', 'stringify') && x.arguments.length === 1)
        return JSON.stringify(string(get(x.arguments[0])));
    if (x.type === 'ObjectExpression') {
        const o = Object.create(null);
        for (const p of x.properties) {
            if (p.type === 'SpreadElement') {
                const extra = get(p.argument);
                check(extra && Object.getPrototypeOf(extra) === null);
                Object.assign(o, extra);
            } else {
                check(!p.computed && !p.method && p.kind === 'init');
                const k = p.key.type === 'Identifier' ? p.key.name : key(p.key);
                check(k !== '__proto__');
                o[k] = get(p.value);
            }
        }
        return o;
    }
    throw unknown;
}

function bind(vars, name, value) {
    check(name.type === 'Identifier' && !vars.has(name.name) &&
        !['load', 'store', 'eval', 'tools', 'String', 'JSON', 'text', 'notify'].includes(name.name));
    vars.set(name.name, value);
}

function command(x, vars, saved, depth) {
    check(x && depth < 8);
    if (x.type === 'AwaitExpression') x = x.argument;
    if (call(x, 'text') && x.arguments.length === 1) return command(x.arguments[0], vars, saved, depth + 1);
    check(x.type === 'CallExpression');
    const args = x.arguments.map(a => literal(a, vars, saved));
    if (member(x.callee, 'tools', 'exec_command')) {
        check(args.length === 1 && args[0] && Object.getPrototypeOf(args[0]) === null);
        const {cmd, workdir = ''} = args[0];
        return [string(cmd), string(workdir)];
    }
    // Recognize the syntax of a call through a saved arrow. Its source is
    // parsed again, never passed to a JS evaluator or used as a module name.
    const ref = x.callee;
    let src;
    if (ref.type === 'Identifier') src = string(vars.get(ref.name)?.[reference]);
    else {
        check(call(ref, 'eval') && ref.arguments.length === 1 && call(ref.arguments[0], 'load'));
        src = string(literal(ref.arguments[0], vars, saved));
    }
    const ast = parse('(' + src + '\n)', syntax);
    const fn = ast.body[0]?.expression;
    check(ast.body.length === 1 && fn?.type === 'ArrowFunctionExpression' && args.length <= fn.params.length);
    const inner = new Map();
    for (const [i, p] of fn.params.entries()) {
        const name = p.type === 'AssignmentPattern' ? p.left : p;
        const value = i < args.length ? args[i] : literal(p.right, inner, saved);
        bind(inner, name, value);
    }
    if (fn.body.type !== 'BlockStatement') return command(fn.body, inner, saved, depth + 1);
    return statements(fn.body.body, inner, saved, depth + 1);
}

function statements(body, vars, saved, depth) {
    let result = null;
    for (const s of body) {
        if (s.type === 'EmptyStatement') continue;
        if (result) {
            // Formatting a result is common. A second tool call invalidates
            // the mapping between the output and a particular command.
            children(s, n => {
                check(!['TaggedTemplateExpression', 'NewExpression', 'ImportExpression'].includes(n.type));
                if (n.type === 'CallExpression') check(call(n, 'text') || call(n, 'notify'));
            });
            continue;
        }
        if (s.type === 'VariableDeclaration') {
            check(s.kind === 'const' && s.declarations.length === 1);
            const {id: name, init} = s.declarations[0];
            if (init.type === 'AwaitExpression') result = command(init, vars, saved, depth);
            else if (call(init, 'eval') && init.arguments.length === 1 && call(init.arguments[0], 'load'))
                bind(vars, name, {[reference]: string(literal(init.arguments[0], vars, saved))});
            else if (init.type === 'ArrowFunctionExpression') bind(vars, name, unknown);
            else bind(vars, name, literal(init, vars, saved));
            continue;
        }
        const x = s.type === 'ReturnStatement' ? s.argument : s.expression;
        if (call(x, 'store') && !depth) {
            check(x.arguments.length === 2);
            saved.set(key(x.arguments[0]), literal(x.arguments[1], vars, saved));
        } else result = command(x, vars, saved, depth);
    }
    check(result);
    return result;
}

function recover(rows, saved = new Map()) {
    const answers = [];
    for (const [id, src, wanted, first] of rows) {
        if (first) saved.clear();
        let answer = null;
        try {
            const {body} = parse(src, syntax);
            // Do not carry an old value across a possible write. Retain only
            // unconditional, statically known writes preceding any unknown code.
            const writes = new Map();
            for (const stmt of body) children(stmt, x => {
                if (!call(x, 'store')) return;
                const k = key(x.arguments[0]);
                writes.set(k, !writes.has(k) && stmt.expression === x);
                saved.delete(k);
            });
            try { answer = statements(body, new Map(), saved, 0); }
            catch (e) { if (e !== unknown && !(e instanceof SyntaxError)) throw e; }
            for (const [k, unique] of writes) if (!unique) saved.delete(k);
        } catch (e) {
            if (e !== unknown && !(e instanceof SyntaxError)) throw e;
            saved.clear();
        }
        answers.push([id, wanted ? answer : null]);
    }
    return answers;
}

// Only carry losslessly serializable literals. Missing bindings stay unknown.
function bindings(saved) {
    const entries = [];
    let remaining = 512 * 1024;
    for (const entry of saved) {
        try {
            const data = JSON.stringify(entry, (_, value) => {
                check(typeof value !== 'symbol' && value?.[reference] === undefined);
                check(typeof value !== 'number' || Number.isFinite(value));
                return value;
            });
            const size = Buffer.byteLength(data) + 1;
            if (size <= remaining) {
                entries.push(entry);
                remaining -= size;
            }
        } catch (e) { if (e !== unknown) throw e; }
    }
    return entries;
}

try {
    const [probe, state, rows] = JSON.parse(require('fs').readFileSync(0, 'utf8'),
        (_, v) => v && typeof v === 'object' && !Array.isArray(v) ? Object.setPrototypeOf(v, null) : v);
    const checks = recover(probe.map(([src, wanted], i) => [i, src, wanted, false]))
        .filter(([i]) => probe[i][1]).map(([, answer]) => answer);
    const saved = new Map(state);
    const answers = recover(rows, saved);
    process.stdout.write(JSON.stringify([checks, answers, bindings(saved)]));
} catch {
    process.exitCode = 1;
}
