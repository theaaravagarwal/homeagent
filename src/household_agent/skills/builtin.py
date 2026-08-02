"""Manifests for first-party skills implemented inside the modular monolith."""

from household_agent.skills.manifest import SkillManifest, SkillToolManifest
from household_agent.tools.registry import ToolRegistry

_GROUPS = {
    "home-control": ("Home control", "home."),
    "calendar-simulator": ("Calendar simulator", "calendar."),
    "email-simulator": ("Email simulator", "email."),
    "order-tracking-simulator": ("Order tracking simulator", "orders."),
    "household-memory": ("Household memory", "memory."),
    "routine-suggestion": ("Routine suggestion", "routine."),
}


def built_in_manifests(registry: ToolRegistry) -> list[SkillManifest]:
    manifests: list[SkillManifest] = []
    for skill_id, (name, prefix) in _GROUPS.items():
        registered = [
            registry.get(item.name)
            for item in registry.definitions()
            if item.name.startswith(prefix)
        ]
        tools = [
            SkillToolManifest(
                name=item.definition.name,
                description=item.definition.description,
                input_schema=item.definition.input_schema,
                output_schema=item.definition.output_schema,
                required_permission=item.definition.required_permission,
                risk_level=item.definition.risk_level,
                privacy_class=item.definition.privacy_class,
                confirmation_required=item.definition.confirmation_required,
                read_only=item.definition.read_only,
                idempotent=item.definition.idempotent,
                timeout_seconds=item.definition.timeout_seconds,
                max_retries=item.definition.max_retries,
                operation=item.operation,
                resource_tags=item.definition.resource_tags,
            )
            for item in registered
        ]
        manifests.append(
            SkillManifest(
                id=skill_id,
                name=name,
                version="0.1.0",
                description=f"Built-in {name.lower()} skill.",
                tools=tools,
                required_permissions={item.required_permission for item in tools},
                built_in=True,
            )
        )
    return manifests
