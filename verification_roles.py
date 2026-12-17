"""Shared safe role exchange for manual and CAPTCHA verification."""
import studio_store
import config

def removal_role(guild,grant):
    rid=studio_store.settings()['verify_remove_role_id']
    if not rid: return None
    role=guild.get_role(rid); me=guild.me
    if not role or not me or role.id in (grant.id,config.get_settings().quarantine_role_id) or role.is_default() or role.managed or role>=me.top_role or not me.guild_permissions.manage_roles:
        raise ValueError('Configured removal role is invalid or above GT Bot.')
    from security import ELEVATED_ROLE_PERMISSIONS
    if any(getattr(role.permissions,p,False) for p in ELEVATED_ROLE_PERMISSIONS):
        raise ValueError("Verification removal role must not be privileged.")
    return role

def complete(member,grant):
    remove=removal_role(member.guild,grant)
    ids={r.id for r in member.roles}
    return grant.id in ids and (remove is None or remove.id not in ids)

async def apply(member,grant,reason):
    remove=removal_role(member.guild,grant)
    if remove is None:
        await member.add_roles(grant,reason=reason)
    else:
        roles={r.id:r for r in member.roles if not r.is_default() and r.id!=remove.id}
        roles[grant.id]=grant
        await member.edit(roles=list(roles.values()),reason=reason)
