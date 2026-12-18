"""Jinja2 StrictUndefined prompt template loader for the 9 V0x sub-agents."""

from v0x.prompts.registry import (
    TEMPLATE_FILES,
    TEMPLATE_VARIABLES,
    load_template_source,
    render_prompt_template,
)

__all__ = [
    "TEMPLATE_FILES",
    "TEMPLATE_VARIABLES",
    "load_template_source",
    "render_prompt_template",
]
