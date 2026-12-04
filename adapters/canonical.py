"""The plugin's own registry: which agents and commands exist (WF-005, AC-6.1).

Every adapter generator asks here instead of globbing `wellforge-plugin/agents/*.md` itself, so
there is one answer to "what are the agents" and an agent added to the plugin reaches every
adapter with no edit to a generator. Needs pyyaml, which every generator already requires.
"""
import glob
import os

import yaml


def _stems(plugin, kind):
    return sorted(os.path.splitext(os.path.basename(f))[0]
                  for f in glob.glob(os.path.join(plugin, kind, "*.md")))


def _frontmatter_name(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---", 4)
    if end < 0:
        return None
    return (yaml.safe_load(text[4:end]) or {}).get("name")


def agents(plugin):
    """Sorted agent ids: the filename stems of `agents/*.md`.

    A file whose frontmatter `name` differs from its stem is ambiguous (the generators used to
    disagree about which one wins), so it raises rather than picking one.
    """
    names = _stems(plugin, "agents")
    for stem in names:
        declared = _frontmatter_name(os.path.join(plugin, "agents", f"{stem}.md"))
        if declared is not None and declared != stem:
            raise ValueError(f"agents/{stem}.md declares name {declared!r}; "
                             f"the file name and the name must match")
    return names


def commands(plugin):
    """Sorted command ids: the filename stems of `commands/*.md`."""
    return _stems(plugin, "commands")
