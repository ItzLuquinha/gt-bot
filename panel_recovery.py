"""Pure helpers for validating persisted Discord Components V2 panels.

A public panel is valid only if its message still exposes the expected custom
IDs. discord.py needs its persistent view registered again after each restart;
message-specific registration protects existing posts from stale dispatch.
"""
from __future__ import annotations


def component_custom_ids(message) -> set[str]:
    result: set[str] = set()
    seen: set[int] = set()

    def visit(component):
        if component is None or id(component) in seen:
            return
        seen.add(id(component))
        if isinstance(component, dict):
            custom_id = component.get('custom_id')
            descendants = (component.get('components', []), component.get('children', []),
                           component.get('items', []))
        else:
            custom_id = getattr(component, 'custom_id', None)
            descendants = (getattr(component, 'children', ()),
                           getattr(component, 'components', ()),
                           getattr(component, 'items', ()))
        if isinstance(custom_id, str):
            result.add(custom_id)
        for children in descendants:
            if isinstance(children, (list, tuple)):
                for child in children:
                    visit(child)
    root = getattr(message, 'components', ()) or ()
    if isinstance(root, dict):
        visit(root)
    else:
        for component in root:
            visit(component)
    return result


def has_banner(message, filename: str) -> bool:
    return any(getattr(attachment, 'filename', None) == filename
               for attachment in getattr(message, 'attachments', ()) or ())


def classify_panel(message, bot_user_id: int, required_ids: set[str], banner: str) -> str:
    """Return 'current', 'stale', or 'unreadable'. Never destroy uncertain posts."""
    if getattr(getattr(message, 'author', None), 'id', None) != bot_user_id:
        return 'stale'
    if not getattr(getattr(message, 'flags', None), 'components_v2', False):
        return 'stale'
    ids = component_custom_ids(message)
    if not ids:
        return 'unreadable'
    if not required_ids.issubset(ids) or not has_banner(message, banner):
        return 'stale'
    return 'current'
