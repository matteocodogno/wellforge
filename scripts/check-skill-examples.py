#!/usr/bin/env python3
"""Every TypeScript example in the Node stack skills type-checks against the versions the
presets pin (specs/20260920-ts-stack-migration, AC-2.2).

  python3 scripts/check-skill-examples.py [--keep] [--plant]     (needs mise: node + pnpm)

Agents copy these examples. Before the TS stack migration they used zod 3 idioms against a
preset on zod 4's doorstep, and nothing could tell, because nothing compiled them.

How:
  - every ```ts / ```tsx / ```typescript block of hono-ts-backend and react-ts-vite becomes
    a module in a scratch project whose dependencies are the presets' own pins (hono-react's
    backend and frontend; the Mantine / TanStack / form libraries from spring-kotlin-react's
    frontend, which the React skill also teaches);
  - the project's OWN modules a block imports (`@/…`, `./…`, `../…`) are rewritten to one
    wildcard module typed `any`: the block is not the whole project, but every LIBRARY call
    in it is checked with the library's real types, which is what a version bump breaks;
  - a name a block uses without defining it is resolved first: a library export it forgot to
    import gets the real import (so that API is still checked), a project name becomes `any`;
  - a block fenced ```ts fragment (or tsx fragment) is skipped and counted: one that cannot
    compile alone by design — several files or variants in one block, a placeholder body,
    an anti-pattern shown as such, or Effect code whose error types come from services the
    snippet does not define (an `any` service erases them, and catchTag then fails for a
    reason that is not the example's). The count is printed, so a jump shows.
  - `tsc --noEmit`, strict except `noImplicitAny` (a snippet's parameters are often typed by
    a context it does not show); an error is reported at the markdown file and line;
  - a name that is a TYPO of one in scope (TS2552, "did you mean …?") is a failure, never
    context: `useEfect` must not pass as `any`;
  - a lint pass over every block, fragments included, fails on zod 3 idioms zod 4 only
    deprecates (they compile, so tsc cannot see them).

--plant adds twenty-six deliberately broken blocks (one for every lint pattern): removed and deprecated zod 3 APIs (split
across lines, chained, with nested parentheses and a comment in the chain, under a `zod`
alias, `.errors` in a catch, `.passthrough()`, `{ message }` in a `.refine` with a statement
body, after a regex holding `{n}`, as a quoted key after `path`, as a check's second
argument after a `'src/*'` string, as a no-value check's only argument (`.int({ message })`),
after a type argument, a function type's included (`z.custom<(a) => T>(fn, { message })`)) and three typos
(of a hono class nothing imports, a React hook's case, a React hook), and expects every one
caught; and eighteen pieces of legitimate code that look close (a notification's `{ message }`,
a schema field named `message`, `formState.errors`) and expects none flagged: the proof that
the check checks, both ways. Exit 0 = every non-fragment block compiles.
"""
import difflib
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILLS = [os.path.join(ROOT, "wellforge-plugin", "skills", s) for s in ("hono-ts-backend", "react-ts-vite")]
TPL = os.path.join(ROOT, "templates")
FENCE = re.compile(r"^```(tsx|typescript|ts)\b([^\n]*)\n(.*?)^```", re.S | re.M)
LOCAL = re.compile(r"""(from\s+|import\s*\(\s*|import\s+)(['"])(\.{1,2}/[^'"]*|@/[^'"]*)\2""")

keep = "--keep" in sys.argv
plant = "--plant" in sys.argv


def pins(path):
    txt = re.sub(r"{%.*?%}", "", open(path, encoding="utf-8").read())
    txt = re.sub(r'(:\s*){{.*?}}', r'\1"x"', txt)      # a bare expression as a value
    txt = re.sub(r"{{.*?}}", "x", txt)                  # one inside a string
    out = {}
    for k in ("dependencies", "devDependencies"):
        out.update(json.loads(txt).get(k, {}))
    return out


def blocks():
    for skill in SKILLS:
        for md in sorted(glob.glob(os.path.join(skill, "**", "*.md"), recursive=True)):
            text = open(md, encoding="utf-8").read()
            for m in FENCE.finditer(text):
                line = text.count("\n", 0, m.start()) + 2      # first code line
                yield md, line, m.group(1), "fragment" in m.group(2), m.group(3)


hono = os.path.join(TPL, "hono-react", "template", "{{ repo_path }}")
spring_fe = os.path.join(TPL, "spring-kotlin-react", "template", "{{ repo_path }}", "frontend", "package.json.jinja")
deps = {}
deps.update(pins(os.path.join(hono, "backend", "package.json.jinja")))
deps.update(pins(os.path.join(hono, "frontend", "package.json.jinja")))
for name, ver in pins(spring_fe).items():          # libraries the React skill teaches beyond hono's
    if name.startswith(("@mantine/", "@tanstack/")) or name in ("react-hook-form", "react-error-boundary", "tailwindcss"):
        deps.setdefault(name, ver)
deps.setdefault("@hono/swagger-ui", "^0.5.0")      # named by one hono-ts-backend example only
deps.setdefault("rollup-plugin-visualizer", "^5.12.0")  # one react-ts-vite performance example
deps.setdefault("@mantine/notifications", deps.get("@mantine/core", "^7.15.1"))

work = tempfile.mkdtemp(prefix="wf-skill-ts-")
src = os.path.join(work, "src")
os.makedirs(src)
json.dump({"name": "skill-examples", "private": True, "type": "module",
           "dependencies": dict(sorted(deps.items()))},
          open(os.path.join(work, "package.json"), "w"), indent=2)
json.dump({"compilerOptions": {"target": "ES2022", "module": "ESNext", "moduleResolution": "bundler",
                               "jsx": "react-jsx", "strict": True, "noImplicitAny": False, "skipLibCheck": True,
                               "noEmit": True, "isolatedModules": True, "types": ["node", "vitest/globals"],
                               "lib": ["ES2023", "DOM", "DOM.Iterable"]},
           "include": ["src"]}, open(os.path.join(work, "tsconfig.json"), "w"), indent=2)
open(os.path.join(src, "_local.d.ts"), "w").write(
    "// The project's own modules, which an example imports but does not contain.\n"
    "declare module '@local/*'\n"
    "declare module '*.css'\n")

# zod 3 idioms that zod 4 only DEPRECATES: they still compile, so the type check cannot see
# them, and agents would keep copying them. Matched on the raw block text (fragments too —
# they teach as much as the rest), across line breaks. `.errors` only on an error variable:
# react-hook-form's `formState.errors` is not zod.
ARGS = r"[^()]*(?:\([^()]*(?:\([^()]*\)[^()]*)*\)[^()]*)*"   # a call's arguments, 2 levels deep
Z = r"(?<![.\w$])(?:z|zod)\s*\.\s*"                         # `z.` / `zod.`, not `foo.z.`
ERRVAR = r"\b(?:e|\w*[eE]rr|\w*[eE]rror)"                    # `e`, `err`, `zerr`, `parseError`
# An object literal with a `message` key anywhere in it: `{ message: … }`, `{ path, message }`,
# `{ 'message': … }`, in KEY position (right after `{` or `,`): not a property read (`iss.message`), not a
# variable used as a value (`{ error: message }`). One level of nested braces / brackets inside it.
MSGOBJ = r"\{(?:[^{}]|\{[^{}]*\})*?(?<=[{,])\s*['\"]?message['\"]?\s*[:,}]"
# A first argument: anything up to its top-level comma, nested () [] {} one or two levels deep.
_G2 = r"(?:[^<>()]|<[^<>()]*>|\([^()]*\))*"                  # generics, 3 levels, (…) => … types
TARGS = r"(?:\s*<(?:[^<>()]|<" + _G2 + r">|\([^()]*\))*>)?"      # an optional type argument
NOT_EFFECT = r"(?<!\bSchema)(?<!\bS)"   # Effect Schema has its own .int/.length({ message }), not zod's
FIRST = r"(?:[^(){}\[\],]|\(" + ARGS + r"\)|\[[^\[\]]*\]|\{[^{}]*\})*"
ZOD3 = re.compile(
    # `z.string(…)` (or `zod.`, `z.coerce.`), then any chain of calls, then a string format zod
    # 4 moved to the top level
    Z + r"(?:coerce\s*\.\s*)?string\s*\(" + ARGS + r"\)(?:\s*\.\s*\w+\s*\(" + ARGS + r"\))*\s*\.\s*"
    r"(email|uuid|guid|url|datetime|date|time|duration|cuid2?|ulid|xid|ksuid|ip|ipv4|ipv6"
    r"|cidr|emoji|nanoid|base64|base64url|jwt|e164)\s*\("
    # ZodError's zod 3 surface on an error-named variable or a catch's `e`
    # (optional chaining included: `res.error?.errors`, `parsed.error?.format()`)
    r"|" + ERRVAR + r"\??\.errors\b|" + ERRVAR + r"\??\.(?:format|flatten)\s*\(|\.passthrough\s*\(\s*\)"
    r"|\brequired_error\b|\binvalid_type_error\b|\berrorMap\b|" + Z + r"nativeEnum\b"
    # `.merge(PascalCase…)`, but not lodash's `_.merge(Defaults, x)` / `lodash.merge(…)`
    r"|(?<!\b_)(?<!\blodash)\.merge\s*\(\s*[A-Z]\w*"
    # zod 4 renamed the custom-message param to `error`. A `message` key in the params object:
    # inside a `.refine(…)` / `.superRefine(…)` call (bounded by the call's own parentheses, so
    # a `{ message }` in the next statement is not this call's); as a check's second argument
    # (`.min(1, { message })`, `.regex(/…/, { message })`); as a type's second argument
    # (`z.enum([…], { message })`, `z.array(x, { message })`); or as a type's first argument
    # (`z.string({ message })`, but not `z.object({ message: … })`, where it is a field).
    r"|\.(?:refine|superRefine)\s*\((?:[^(){}]|\(" + ARGS + r"\)|\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\})*?" + MSGOBJ
    + r"|" + NOT_EFFECT + r"\.(?:min|max|length|gt|gte|lt|lte|regex|startsWith|endsWith|includes|multipleOf|size)\s*\("
    + FIRST + r",\s*" + MSGOBJ
    # …a check that takes no value has its params as the FIRST argument: `.int({ message })`
    + r"|" + NOT_EFFECT + r"\.(?:int|positive|negative|nonnegative|nonpositive|finite|safe|nonempty)\s*\(\s*" + MSGOBJ
    + r"|" + Z + r"\w+" + TARGS + r"\s*\(" + FIRST + r",\s*" + MSGOBJ
    + r"|" + Z + r"(?!object\b|looseObject\b|strictObject\b)\w+" + TARGS + r"\s*\(\s*" + MSGOBJ
    + r"|\bZodIssueCode\b|\bZodSchema\b|\bZodTypeAny\b", re.S)

def _regex_may_start(out):
    """A `/` starts a regex literal (not a division) after an operator, an opening bracket, a
    comma, or `return`/`typeof`/`case` — the usual heuristic; a parser would know for sure."""
    prev = "".join(out[-40:]).rstrip()
    return not prev or prev[-1] in "(,=:[!&|?{};+-*%<>~^" or re.search(r"\b(?:return|typeof|case)$", prev)


def lint_text(code):
    """The block as the lint reads it: comments blanked and string contents blanked, quotes
    kept, newlines kept (so line numbers hold), and regex-literal bodies blanked the same way.
    A comment inside a chain must not break the match, and a `/*`, a quote, a `{n}` or an
    unbalanced `(` inside a string or a regex ('src/*', /^[A-Z]{2}$/) must not be read as
    code. Template literals are blanked whole, `${…}` included."""
    out, i, n = [], 0, len(code)
    blank = lambda t: re.sub(r"[^\n]", " ", t)
    while i < n:
        c = code[i]
        if c in "'\"`":
            j = i + 1
            while j < n and code[j] != c and not (c != "`" and code[j] == "\n"):
                j += 2 if code[j] == "\\" else 1
            body = code[i + 1:j]       # a bare identifier ('message', 'custom') is kept: it
            # cannot fake a bracket or a comment, and `{ 'message': … }` must still read as a key
            out.append(c + (body if re.fullmatch(r"[A-Za-z_$][\w$]*", body) else blank(body))
                       + (c if j < n and code[j] == c else ""))
            i = j + 1 if j < n and code[j] == c else j
        elif c == "/" and not code.startswith(("//", "/*"), i) and _regex_may_start(out):
            j = i + 1                                  # a regex literal: blank its body
            in_class = False
            while j < n and code[j] != "\n" and (in_class or code[j] != "/"):
                if code[j] == "\\": j += 1
                elif code[j] == "[": in_class = True
                elif code[j] == "]": in_class = False
                j += 1
            if j < n and code[j] == "/":
                out.append("/" + blank(code[i + 1:j]) + "/"); i = j + 1
            else:
                out.append(c); i += 1
        elif code.startswith("//", i):
            j = code.find("\n", i)
            j = n if j < 0 else j
            out.append(blank(code[i:j])); i = j
        elif code.startswith("/*", i):
            j = code.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(blank(code[i:j])); i = j
        else:
            out.append(c); i += 1
    # `=>` becomes `=:` (same length): its `>` would otherwise close a type argument early
    # (`z.custom<() => void>(…)`); no pattern reads arrows.
    return "".join(out).replace("=>", "=:")

where = {}
checked = skipped = 0
items = list(blocks())
if plant:
    items += [
        ("<planted:zod3-error>", 1, "ts", False,
         "import { z } from 'zod'\nexport const f = (e: z.ZodError) => e.errors\n"),
        ("<planted:zod3-deprecated>", 1, "ts", False,
         "import { z } from 'zod'\nexport const Email = z\n  .string()\n  .email('bad email')\n"),
        ("<planted:zod3-refine-message>", 1, "ts", False,
         "import { z } from 'zod'\nexport const Range = z.object({ a: z.number(), b: z.number() })\n"
         "  .refine(d => d.b > d.a, {\n    message: 'b must exceed a',\n  })\n"),
        ("<planted:zod3-chained>", 1, "ts", False,
         "import { z } from 'zod'\nexport const Id = z.string().trim().uuid({ error: 'bad' })\n"),
        ("<planted:zod3-nested-chain>", 1, "ts", False,
         "import { z } from 'zod'\nexport const Id = z.string({ message: 'Required' })\n"
         "  .regex(/^a(b)/)\n  // a comment inside the chain\n  .uuid()\n"),
        ("<planted:zod3-alias>", 1, "ts", False,
         "import * as zod from 'zod'\nexport const At = zod.string().date()\n"),
        ("<planted:zod3-catch-errors>", 1, "ts", False,
         "export const f = (g: () => void) => { try { g() } catch (e: any) { return e.errors } }\n"),
        ("<planted:zod3-passthrough>", 1, "ts", False,
         "import { z } from 'zod'\nexport const Loose = z.object({ a: z.string() }).passthrough()\n"),
        ("<planted:zod3-check-message>", 1, "ts", False,
         "import { z } from 'zod'\nconst glob = 'src/*'\nexport const Name = z.string().min(1, { message: 'Required' })\n"),
        ("<planted:zod3-refine-body>", 1, "ts", False,
         "import { z } from 'zod'\nexport const P = z.string().refine(v => { const n = v.length; return n > 1 },\n"
         "  { message: 'too short' })\n"),
        ("<planted:zod3-regex-message>", 1, "ts", False,
         "import { z } from 'zod'\nexport const Code = z.string().regex(/^[A-Z]{2}\\d{4}$/, { message: 'bad' })\n"),
        ("<planted:zod3-message-key>", 1, "ts", False,
         "import { z } from 'zod'\nexport const P = z.object({ a: z.string(), b: z.string() })\n"
         "  .refine(d => d.a === d.b, { path: ['b'], 'message': 'must match' })\n"),
        ("<planted:zod3-noarg-check>", 1, "ts", False,
         "import { z } from 'zod'\nexport const Qty = z.number().int({ message: 'whole' }).positive({ message: '>0' })\n"),
        ("<planted:zod3-type-arg>", 1, "ts", False,
         "import { z } from 'zod'\nexport const Px = z.custom<`${number}px`>(v => typeof v === 'string', { message: 'px' })\n"),
        ("<planted:zod3-fn-type-arg>", 1, "ts", False,
         "import { z } from 'zod'\nexport const Cb = z.custom<(a: string) => Record<string, Array<number>>>(\n"
         "  v => typeof v === 'function', { message: 'callback' })\n"),
        ("<planted:zod3-error-format>", 1, "ts", False,
         "export const f = (parseError: any) => [parseError.format(), parseError?.flatten()]\n"),
        ("<planted:zod3-optional-errors>", 1, "ts", False,
         "export const f = (res: any) => res.error?.errors\n"),
        ("<planted:zod3-native-enum>", 1, "ts", False,
         "import { z } from 'zod'\nenum Role { A = 'a' }\nexport const R = z.nativeEnum(Role)\n"),
        ("<planted:zod3-merge>", 1, "ts", False,
         "import { z } from 'zod'\nconst BaseSchema = z.object({ a: z.string() })\nexport const S = z.object({ b: z.string() }).merge(BaseSchema)\n"),
        ("<planted:zod3-issue-code>", 1, "ts", False,
         "import { z } from 'zod'\nexport const code = z.ZodIssueCode.custom\n"),
        ("<planted:zod3-zodschema>", 1, "ts", False,
         "import { z } from 'zod'\nexport type V = z.ZodSchema<string>\n"),
        ("<planted:zod3-zodtypeany>", 1, "ts", False,
         "import { z } from 'zod'\nexport const take = (s: z.ZodTypeAny) => s\n"),
        ("<planted:zod3-type-first-message>", 1, "ts", False,
         "import { z } from 'zod'\nexport const N = z.number({ message: 'a number' })\n"),
        ("<planted:typo-unimported>", 1, "ts", False,
         "export const fail = () => { throw new HTTPExeption(404, { message: 'x' }) }\n"),
        ("<planted:typo-case>", 1, "tsx", False,
         "import { useState } from 'react'\nexport const useN = () => usestate(0)\n"),
        ("<planted:typo>", 1, "tsx", False,
         "import { useEffect } from 'react'\nexport const useTick = () => useEfect(() => {}, [])\n"),
    ]
idioms = {}
for md, line, lang, fragment, code in items:
    for m in ZOD3.finditer(lint_text(code)):
        at = line + code.count("\n", 0, m.start())
        # quoted from the ORIGINAL text (the lint copy has the same offsets, blanked)
        idioms.setdefault((md, line), []).append(
            f"line {at}: zod 3 idiom `{' '.join(code[m.start():m.end()].split())[:160]}`")
for i, (md, line, lang, fragment, code) in enumerate(items):
    if fragment:
        skipped += 1
        continue
    checked += 1
    ext = "tsx" if lang == "tsx" else "ts"         # the fence says; a `<T>` generic is not JSX
    name = f"b{i:03d}.{ext}"
    body = LOCAL.sub(lambda m: f"{m.group(1)}{m.group(2)}@local/{m.group(3).lstrip('./@')}{m.group(2)}", code)
    open(os.path.join(src, name), "w").write(body + "\nexport {}\n")
    where[name] = (md, line, 0)                    # file, first code line, injected lines

# One stub per project module the examples import: every name imported from it is both a
# value and a type of `any` (a shorthand `declare module` gives values only, and an example
# that imports `type User` from '@/db/schema' would fail for a reason that is not its own).
stubs = {}
for name in where:
    code = open(os.path.join(src, name)).read()
    for m in re.finditer(r"import\s+(type\s+)?([^;'\"]*?)\s+from\s+['\"](@local/[^'\"]+)['\"]", code):
        spec, mod = m.group(2), m.group(3)
        entry = stubs.setdefault(mod, {"names": set(), "default": False, "ns": False})
        if spec.lstrip().startswith("* as"):
            entry["ns"] = True
            continue
        brace = re.search(r"{([^}]*)}", spec)
        if brace:
            for part in brace.group(1).split(","):
                part = re.sub(r"^\s*type\s+", "", part).strip()
                if part:
                    entry["names"].add(part.split(" as ")[0].strip())
        if re.match(r"\s*[A-Za-z_$][\w$]*\s*(,|$)", spec):
            entry["default"] = True
with open(os.path.join(src, "_local.d.ts"), "a") as d:
    for mod, e in sorted(stubs.items()):
        body = "".join(f"  export const {n}: any\n  export type {n} = any\n" for n in sorted(e["names"]))
        if e["default"]:
            body += "  const _default: any\n  export default _default\n"
        d.write(f"declare module '{mod}' {{\n{body}}}\n")

run = lambda *a, **k: subprocess.run(["mise", "x", "node@22", "pnpm@10", "--", *a], cwd=work,
                                     capture_output=True, text=True, **k)
inst = run("pnpm", "install", "--silent", "--ignore-scripts", "--config.strict-peer-dependencies=false")
if inst.returncode != 0:
    print(inst.stdout[-2000:], inst.stderr[-2000:])
    sys.exit("check-skill-examples: dependency install failed")
# A snippet uses names it does not define. Two kinds, resolved before judging:
#  - a LIBRARY name it forgot to import (`Effect`, `eq`, `pgTable`, `createRoute`…): the real
#    import is added, so the library API is still checked — that is the point of the check;
#  - the project's OWN names (`db`, `users`, `userService`…): declared `any`, as an import of
#    a project module is. Iterated until stable.
LIBRARY = {}
for mod, names in {
    "effect": "Effect Data Context Layer Either Option pipe Schedule Duration Exit Cause Match Ref Scope Stream Schema",
    "drizzle-orm": "eq ne gt gte lt lte and or not sql desc asc inArray isNull isNotNull like ilike count relations between exists",
    "drizzle-orm/pg-core": "pgTable uuid text varchar timestamp integer boolean serial jsonb numeric pgEnum index uniqueIndex primaryKey bigint real doublePrecision date",
    "@hono/zod-openapi": "createRoute OpenAPIHono z",
    "hono": "Hono",
    "react": "useState useEffect useMemo useCallback useRef useContext createContext Suspense lazy memo forwardRef useReducer useTransition useDeferredValue Fragment",
    "@tanstack/react-query": "useQuery useMutation useQueryClient QueryClient QueryClientProvider queryOptions useSuspenseQuery",
    "@tanstack/react-router": "createRoute createRootRoute createRouter Link Outlet useNavigate useParams RouterProvider createFileRoute",
    "@mantine/core": "Button TextInput Stack Group Card Text Title Table Modal Select Paper Container Loader Alert Badge Textarea NumberInput Checkbox Switch Flex Box Skeleton Center Anchor PasswordInput MantineProvider AppShell",
    "@mantine/notifications": "notifications Notifications",
    "react-hook-form": "useForm Controller",
    "vitest": "describe it expect vi beforeEach afterEach beforeAll afterAll test",
}.items():
    for n in names.split():
        LIBRARY.setdefault(n, mod)
# Every name the skills import from a LIBRARY anywhere — the widest honest "known" set: a
# snippet that uses one without importing gets the real import (its API stays checked), and
# a near-miss of one is a typo (`HTTPExeption` when another example imports HTTPException).
SKILL_IMPORTS, _sources = {}, {}
for _md, _ln, _lang, _frag, _code in items:
    for grp, mod in re.findall(r"import\s+(?:type\s+)?\{([^}]*)\}\s*from\s*['\"]([^'\".@][^'\"]*|@[^/'\"]+/[^'\"]+)['\"]", _code):
        for part in grp.split(","):
            nm = re.sub(r"^\s*type\s+", "", part).split(" as ")[-1].strip()
            if nm and not mod.startswith("@local"):
                _sources.setdefault(nm, set()).add(mod)
# A name imported from several modules (`defineConfig`: vite, vitest/config, drizzle-kit) is
# ambiguous: injecting one of them would type-check the snippet against the wrong API.
SKILL_IMPORTS = {nm: next(iter(mods)) for nm, mods in _sources.items() if len(mods) == 1}
# The libraries' own vocabulary, from the type declarations installed above: every name a
# direct dependency's .d.ts exports. Used only to recognise TYPOS (`HTTPExeption` is a
# near-miss of hono's HTTPException even if no skill imports it), never to inject imports.
LIB_EXPORTS = set()
for dep in deps:
    root = os.path.join(work, "node_modules", dep)
    for dts in sorted(glob.glob(os.path.join(root, "**", "*.d.ts"), recursive=True)):
        try:
            LIB_EXPORTS.update(re.findall(
                r"export\s+(?:declare\s+)?(?:abstract\s+)?(?:class|function|const|interface|type|enum)\s+([A-Za-z_$][\w$]*)",
                open(dts, encoding="utf-8", errors="ignore").read()))
        except OSError:
            pass
typed_any = set()
for _pass in range(4):
    tsc = run("pnpm", "exec", "tsc", "-p", ".")
    missing = {}
    for l in (tsc.stdout + tsc.stderr).splitlines():
        m = re.match(r"src/(b\d+\.tsx?)\(\d+,\d+\): error TS(2304|2503|2749|2693): .*?'([A-Za-z_$][\w$]*)'", l)
        if m:
            missing.setdefault(m.group(1), set()).add(m.group(3))
    if not missing:
        break
    for name, ids in missing.items():
        path = os.path.join(src, name)
        code = open(path).read()
        head = []
        imported = set(re.findall(r"import\s+(?:type\s+)?\{([^}]*)\}", code))
        imported = {p.strip().split(" as ")[-1].strip() for grp in imported for p in grp.split(",") if p.strip()}
        known = set(LIBRARY) | set(SKILL_IMPORTS) | imported
        for ident in sorted(ids):
            # The libraries' whole vocabulary only for PascalCase names (a class or type, as
            # `HTTPExeption`): matched against thousands of exports, a project's lower-case
            # variable (`products`, `root`) would find a near-miss by sheer volume.
            known_here = known | LIB_EXPORTS if ident[:1].isupper() else known
            # A near-miss of a name the block imports or a library exports is a TYPO
            # (`useEfect`, `usestate`, `HTTPExeption`), not context: it stays an error.
            # The one exemption is the instance-of-a-class convention, lower-camel of a
            # PascalCase name (`queryClient` for `QueryClient`).
            near = [k for k in difflib.get_close_matches(ident, known_here, n=3, cutoff=0.85)
                    if ident != k[:1].lower() + k[1:]]
            if ident not in known_here and near:
                continue
            if re.search(r"\b(?:const|let|var|function|class|type|interface|enum)\s+" + re.escape(ident) + r"\b", code):
                continue
            if ident == "React":
                head.append("import React from 'react'")
            elif ident in LIBRARY or ident in SKILL_IMPORTS:
                head.append(f"import {{ {ident} }} from '{LIBRARY.get(ident) or SKILL_IMPORTS[ident]}'")
            else:
                head.append(f"declare const {ident}: any; type {ident} = any")
                typed_any.add(ident)
        if head:
            open(path, "w").write("\n".join(head) + "\n" + code)
            md0, line0, off = where[name]
            where[name] = (md0, line0, off + len(head))
errors = {}
for l in (tsc.stdout + tsc.stderr).splitlines():
    m = re.match(r"src/(b\d+\.tsx?)\((\d+),\d+\): (error TS\d+: .*)", l)
    if m and m.group(1) in where:
        md, line, off = where[m.group(1)]
        errors.setdefault((md, line), [f"({m.group(1)})"]).append(f"+{int(m.group(2)) - 1 - off}: {m.group(3)}")
for key, found in idioms.items():
    errors.setdefault(key, ["(zod 3)"]).extend(found)
for (md, line), errs in sorted(errors.items()):
    print(f"  FAIL  {md if md.startswith('<planted') else os.path.relpath(md, ROOT)}:{line}")
    for e in errs[:6]:
        print(f"          {e}")
if keep:
    print(f"kept: {work}")
else:
    shutil.rmtree(work)
print(f"\nproject names typed `any` ({len(typed_any)}): {', '.join(sorted(typed_any))}")
print(f"\nskill examples: {checked} checked, {skipped} fragments skipped, "
      f"{len(errors)} failing block(s)")
if plant:
    # Built from the planted blocks themselves: a second hand-written list drifted from them.
    want = {md for md, *_ in items if md.startswith("<planted")}
    caught = {md for md, _ in errors if md.startswith("<planted")}
    for w in sorted(want):
        print(f"plant: {w} " + ("caught" if w in caught else "NOT caught"))
    # …and the other half of the proof: legitimate code the lint must NOT flag. A lint that
    # cries wolf on a Mantine notification or a schema field named `message` gets switched off.
    clean = [
        "const A = z.string().refine(v => v.length > 1)\nnotifications.show({ message: 'Saved' })",
        "z.object({ message: z.string() })",
        "const { formState: { errors } } = form",
        "terrain.errors; referrer.errors; errors.errors",
        "foo.z.string({ message: 'x' })",
        "const glob = 'src/*'; const url = 'http://x//y'",
        "z.string().refine(fn, { error: 'x' })",
        "toast.show(x, { message: 'y' })",
        "class NotFound extends Data.TaggedError('NotFound')<{ message: string }> {}",
        "z.object({ id: z.string(), message: z.string() })",
        "z.string().superRefine((v, ctx) => { ctx.addIssue({ code: 'custom', message: 'x' }) })",
        "register('age', { min: { value: 1, message: 'x' } }); c.json({ message: 'bad' }, 400)",
        "z.string().regex(/^\\+?[1-9]\\d{1,14}$/, { error: 'x' }); const half = a / b / c",
        "z.number().int({ error: 'whole' }).positive(); z.custom<string>(isString, { error: 'x' })",
        "const cfg = _.merge(Defaults, overrides); const all = lodash.merge(Base, x)",
        "Schema.Number.pipe(Schema.int({ message: () => 'whole' }), Schema.length(3, { message: () => 'x' }))",
        "z.string().min(1, { error: (iss) => iss.message }); z.string({ error: (iss) => iss.message })",
        "const req = (message: string) => z.string().min(1, { error: message }).refine(ok, { error: message })",
    ]
    flagged = [c for c in clean if ZOD3.search(lint_text(c))]
    for c in clean:
        print("clean: " + ("FLAGGED " if c in flagged else "not flagged ") + " ".join(c.split())[:70])
    real = [k for k in errors if not k[0].startswith("<planted")]
    sys.exit(0 if caught == want and not real and not flagged else 1)
sys.exit(1 if errors else 0)
