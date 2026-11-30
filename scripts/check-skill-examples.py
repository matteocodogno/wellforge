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
  - `tsc --noEmit`, strict; an error is reported at the markdown file and line it came from.

--plant adds one deliberately broken block (a zod 3 idiom) and expects the run to FAIL
naming it: the proof that the check checks. Exit 0 = every non-fragment block compiles.
"""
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

where = {}
checked = skipped = 0
items = list(blocks())
if plant:
    items.append(("<planted>", 1, "ts", False,
                  "import { z } from 'zod'\nexport const E = z.string().email().nonempty()\n"
                  "export const f = (e: z.ZodError) => e.errors\n"))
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
for _pass in range(4):
    tsc = run("pnpm", "exec", "tsc", "-p", ".")
    missing = {}
    for l in (tsc.stdout + tsc.stderr).splitlines():
        m = re.match(r"src/(b\d+\.tsx?)\(\d+,\d+\): error TS(2304|2503|2552|2749|2693): .*?'([A-Za-z_$][\w$]*)'", l)
        if m:
            missing.setdefault(m.group(1), set()).add(m.group(3))
    if not missing:
        break
    for name, ids in missing.items():
        path = os.path.join(src, name)
        code = open(path).read()
        head = []
        for ident in sorted(ids):
            if re.search(r"\b(?:const|let|var|function|class|type|interface|enum)\s+" + re.escape(ident) + r"\b", code):
                continue
            if ident in LIBRARY:
                head.append(f"import {{ {ident} }} from '{LIBRARY[ident]}'")
            else:
                head.append(f"declare const {ident}: any; type {ident} = any")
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
for (md, line), errs in sorted(errors.items()):
    print(f"  FAIL  {os.path.relpath(md, ROOT) if md != '<planted>' else md}:{line}")
    for e in errs[:6]:
        print(f"          {e}")
if keep:
    print(f"kept: {work}")
else:
    shutil.rmtree(work)
print(f"\nskill examples: {checked} checked, {skipped} fragments skipped, "
      f"{len(errors)} failing block(s)")
if plant:
    planted = any(md == "<planted>" for md, _ in errors)
    print("plant: the broken block was " + ("caught" if planted else "NOT caught"))
    sys.exit(0 if planted else 1)
sys.exit(1 if errors else 0)
