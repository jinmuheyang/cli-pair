"""Claude Code CLI provider package for `cli-pair` and standalone `claude-pair` bundles."""

from .adapter import CAPABILITIES, build_parser, get_ops_config, main

__all__ = [
    "CAPABILITIES",
    "build_parser",
    "get_ops_config",
    "main",
]
