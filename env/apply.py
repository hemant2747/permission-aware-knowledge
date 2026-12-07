"""env/apply.py - switch .env to a profile from env/ without losing this machine's secrets.

Purpose
    A profile (env/ollama-json.env, env/openai.env, ...) lists only the values that differ from .env.example.
    This script writes .env = .env.example with the profile's values filled in, and KEEPS the values of the
    secrets and personal settings already in .env (AGENT_SERVICE_TOKEN, JWT_SECRET, LLM_API_KEY,
    EMBEDDING_API_KEY, AZURE_OPENAI_ENDPOINT, ENTRA_*) unless the profile sets them. A missing
    AGENT_SERVICE_TOKEN is generated. The previous .env is saved as .env.bak.
    Standard library only - runs with any Python 3.10+.

Outcome
    python env/apply.py ollama-json     -> .env for local Ollama
    python env/apply.py --list          -> the available profiles
    Next start-all.sh / start-all.ps1 rebuilds the index if the embedding model changed.

Used by
    Makefile ("make env PROFILE=..."), tasks.ps1 (".\\tasks.ps1 env <profile>"), developers.
"""
from __future__ import annotations  # postponed annotations

import re  # KEY=value lines
import secrets  # new service token
import shutil  # .env.bak
import sys  # arguments, exit code
from pathlib import Path  # files

# used here by main
ROOT = Path(__file__).resolve().parent.parent  # repository root
KEEP = {"AGENT_SERVICE_TOKEN", "JWT_SECRET", "LLM_API_KEY", "EMBEDDING_API_KEY", "AZURE_OPENAI_ENDPOINT",  # used here by main
        "ENTRA_TENANT_ID", "ENTRA_AUDIENCE"}  # carried over from the current .env unless the profile sets them
# used here by main, values
LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=(.*)$")  # KEY=value


def values(path: Path) -> dict[str, str]:  # used here by main
    """KEY -> value of a .env-style file (comments ignored)."""
    out = {}  # result
    if path.exists():  # no file = no values
        for line in path.read_text(encoding="utf-8").splitlines():  # each line
            m = LINE.match(line.strip())  # assignment?
            if m:  # an assignment
                out[m.group(1)] = m.group(2)  # later lines win
    return out  # KEY -> value


# used here by  and at module level
def main(argv: list[str]) -> int:  # entry point; returns the exit code
    profiles = sorted(p.stem for p in (ROOT / "env").glob("*.env"))  # available profiles
    if not argv or argv[0] in ("-h", "--help", "--list"):  # no profile given
        print("profiles:", ", ".join(profiles))  # what can be applied
        print("usage: python env/apply.py <profile>")  # how to call it
        return 0  # nothing written
    name = argv[0]  # requested profile
    if name not in profiles:  # unknown profile
        print(f"no profile '{name}' - choose one of: {', '.join(profiles)}")  # list the valid ones
        return 1  # nothing written
    profile = values(ROOT / "env" / f"{name}.env")  # the profile's values
    current = values(ROOT / ".env")  # this machine's values
    for k in KEEP:  # keep secrets the profile does not set (placeholders like REPLACE-ME do not count)
        if current.get(k) and ("REPLACE-ME" not in profile.get(k, "REPLACE-ME")):  # the profile has a real value
            continue  # the profile sets a real value: use it
        if current.get(k):  # otherwise keep this machine's value
            profile[k] = current[k]  # keep this machine's value
    profile.setdefault("AGENT_SERVICE_TOKEN", secrets.token_urlsafe(32))  # always have a token
    if not profile["AGENT_SERVICE_TOKEN"]:  # empty in .env
        profile["AGENT_SERVICE_TOKEN"] = secrets.token_urlsafe(32)  # generate one
    lines, seen = [], set()  # new .env
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():  # keep the example's comments
        m = LINE.match(line)  # assignment line?
        if m and m.group(1) in profile:  # the profile overrides it
            lines.append(f"{m.group(1)}={profile[m.group(1)]}")  # profile value
            seen.add(m.group(1))  # remember it was placed
        else:  # the profile does not set this key: keep the .env.example value
            lines.append(line)  # comment or default
    extra = [k for k in profile if k not in seen]  # values the example does not list
    if extra:  # append them at the end
        # keys the profile sets that .env.example does not have
        lines += ["", f"# extra settings from env/{name}.env"] + [f"{k}={profile[k]}" for k in extra]
    if (ROOT / ".env").exists():  # keep the previous file
        shutil.copyfile(ROOT / ".env", ROOT / ".env.bak")  # one-step undo
    # first line of the new .env: which profile it came from
    header = f"# .env - applied profile env/{name}.env (python env/apply.py {name}); previous file in .env.bak"
    (ROOT / ".env").write_text(header + "\n" + "\n".join(lines) + "\n", encoding="utf-8")  # write the new .env
    # what was kept
    print(f"wrote .env from env/{name}.env (kept: {', '.join(sorted(k for k in KEEP if current.get(k))) or 'nothing'})")
    print("next: ./start-all.sh   (rebuilds the index if the embedding model changed)")  # what to do next
    return 0  # success


if __name__ == "__main__":  # run as a script: python env/apply.py <profile>
    sys.exit(main(sys.argv[1:]))  # exit code 0 = .env written
