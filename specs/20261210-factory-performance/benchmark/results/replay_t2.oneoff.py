import os, subprocess, sys, shutil, importlib.util
B="/Users/hermes/claude-workspace/repos/wellforge-wf024/specs/20261210-factory-performance/benchmark"
s=importlib.util.spec_from_file_location("h",f"{B}/harness.py"); H=importlib.util.module_from_spec(s); s.loader.exec_module(H)
rid=sys.argv[1]; repo=f"{H.BENCH}/{rid}/repo"
t0=float(sys.argv[2])
for line in subprocess.run(["git","-C",repo,"log","--reverse","--format=%H %ct %s"],capture_output=True,text=True).stdout.splitlines()[1:]:
    sha,ct,subj=line.split(" ",2)
    wt=f"{H.BENCH}/_judge/{rid}-{sha[:7]}"
    subprocess.run(["git","-C",repo,"worktree","add","-q","--detach",wt,sha],check=True)
    try:
        os.symlink(f"{repo}/backend/node_modules",f"{wt}/backend/node_modules")
        shutil.copy(f"{B}/tasks/t2/greeting.heldout.test.ts",f"{wt}/backend/src/greeting.heldout.test.ts")
        p=subprocess.run("pnpm exec vitest run src/greeting.heldout.test.ts",shell=True,cwd=f"{wt}/backend",capture_output=True,text=True,env=dict(os.environ,PATH=H.PATH,CI="1"),timeout=300)
        print(sha[:7], round((int(ct)-t0)/60,1), "PASS" if p.returncode==0 else "FAIL", subj[:70])
    finally:
        subprocess.run(["git","-C",repo,"worktree","remove","--force",wt]); subprocess.run(["git","-C",repo,"worktree","prune"])
