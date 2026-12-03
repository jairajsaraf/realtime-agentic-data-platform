"""Wheel build hook: ship the tracked docs that the agent's search_docs tool reads.

The files land under rtdp/agent/_docs with their repo-relative paths, chosen by the same allowlist
the tool uses (rtdp.agent.docs.allowed_paths). A build context without some of them (the Docker
image copies only src/ and README.md) ships what is there. Editable installs read the repo in
place and get nothing.
"""

import importlib.util
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class DocsBuildHook(BuildHookInterface):
    def initialize(self, version, build_data):
        if version != "standard":
            return
        spec = importlib.util.spec_from_file_location(
            "_rtdp_docs", Path(self.root, "src", "rtdp", "agent", "docs.py")
        )
        docs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(docs)
        for rel, path in docs.allowed_paths(Path(self.root)):
            build_data["force_include"][str(path)] = f"rtdp/agent/_docs/{rel}"
