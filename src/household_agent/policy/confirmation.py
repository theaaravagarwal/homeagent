"""Exact-payload confirmation workflow."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select

from household_agent.domain.enums import ConfirmationStatus, IdentityAssurance, RiskLevel, UserRole
from household_agent.domain.schemas import ConfirmationDecision, ConfirmationRequest, ProposedAction
from household_agent.errors import AuthorizationError, ErrorCode, HouseholdError, NotFoundError
from household_agent.identity.service import ActorContext
from household_agent.persistence.database import ConfirmationRow, Database


def canonical_action_hash(action: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(action, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class ConfirmationService:
    def __init__(self, database: Database, ttl_seconds: int = 300) -> None:
        self.database = database
        self.ttl_seconds = ttl_seconds

    async def create(
        self,
        household_id: UUID,
        action: ProposedAction,
        eligible_roles: set[UserRole],
    ) -> ConfirmationRequest:
        action_json = action.model_dump(mode="json")
        action_hash = canonical_action_hash(action_json)
        confirmation_id = uuid4()
        now = datetime.now(UTC)
        expires = now + timedelta(seconds=self.ttl_seconds)
        async with self.database.session() as session:
            session.add(
                ConfirmationRow(
                    id=str(confirmation_id),
                    household_id=str(household_id),
                    requesting_user_id=str(action.requester_user_id)
                    if action.requester_user_id
                    else None,
                    action_json=action_json,
                    action_hash=action_hash,
                    explanation=action.explanation,
                    risk_level=int(action.risk_level),
                    eligible_roles=[role.value for role in eligible_roles],
                    status=ConfirmationStatus.PENDING.value,
                    expires_at=expires,
                    created_at=now,
                    decided_by_user_id=None,
                    executed_at=None,
                )
            )
        return ConfirmationRequest(
            id=confirmation_id,
            household_id=household_id,
            requesting_user_id=action.requester_user_id,
            action=action,
            action_hash=action_hash,
            explanation=action.explanation,
            exact_parameters=action.invocation.arguments,
            risk_level=action.risk_level,
            expires_at=expires,
            eligible_approver_roles=eligible_roles,
            created_at=now,
        )

    async def decide(
        self,
        confirmation_id: UUID,
        actor: ActorContext,
        approved: bool,
        supplied_action_hash: str,
    ) -> ConfirmationDecision:
        if actor.user is None:
            raise AuthorizationError("identified approver required")
        async with self.database.session() as session:
            row = await session.get(ConfirmationRow, str(confirmation_id))
            if row is None:
                raise NotFoundError("confirmation not found")
            if row.status != ConfirmationStatus.PENDING.value:
                raise HouseholdError(
                    ErrorCode.CONFLICT, "confirmation is no longer pending", status_code=409
                )
            if _aware(row.expires_at) <= datetime.now(UTC):
                row.status = ConfirmationStatus.EXPIRED.value
                raise HouseholdError(ErrorCode.CONFLICT, "confirmation expired", status_code=409)
            if supplied_action_hash != row.action_hash:
                raise HouseholdError(
                    ErrorCode.CONFLICT,
                    "approved payload does not match the proposed action",
                    status_code=409,
                )
            eligible = {UserRole(value) for value in row.eligible_roles}
            if actor.role not in eligible and not actor.is_root:
                raise AuthorizationError("user is not an eligible approver")
            if (
                row.risk_level >= int(RiskLevel.SECURITY_FINANCIAL)
                and actor.assurance is not IdentityAssurance.TRUSTED_DEVICE
            ):
                raise AuthorizationError("trusted-device assurance is required")
            row.status = (
                ConfirmationStatus.APPROVED.value if approved else ConfirmationStatus.REJECTED.value
            )
            row.decided_by_user_id = str(actor.user_id)
        return ConfirmationDecision(
            confirmation_id=confirmation_id,
            approver_user_id=actor.user.id,
            approved=approved,
            action_hash=supplied_action_hash,
            assurance=actor.assurance,
        )

    async def get_pending(self, household_id: UUID) -> list[ConfirmationRequest]:
        async with self.database.session() as session:
            result = await session.execute(
                select(ConfirmationRow).where(
                    ConfirmationRow.household_id == str(household_id),
                    ConfirmationRow.status == ConfirmationStatus.PENDING.value,
                )
            )
            rows = result.scalars().all()
        return [self._schema(row) for row in rows]

    async def approved_action(self, confirmation_id: UUID) -> tuple[dict[str, Any], str]:
        async with self.database.session() as session:
            row = await session.get(ConfirmationRow, str(confirmation_id))
            if row is None:
                raise NotFoundError("confirmation not found")
            if row.status != ConfirmationStatus.APPROVED.value:
                raise HouseholdError(
                    ErrorCode.CONFLICT, "confirmation is not approved", status_code=409
                )
            if canonical_action_hash(row.action_json) != row.action_hash:
                raise HouseholdError(
                    ErrorCode.CONFLICT, "confirmation payload was modified", status_code=409
                )
            row.status = ConfirmationStatus.EXECUTED.value
            row.executed_at = datetime.now(UTC)
            return row.action_json, row.action_hash

    @staticmethod
    def _schema(row: ConfirmationRow) -> ConfirmationRequest:
        action = ProposedAction.model_validate(row.action_json)
        return ConfirmationRequest(
            id=UUID(row.id),
            household_id=UUID(row.household_id),
            requesting_user_id=UUID(row.requesting_user_id) if row.requesting_user_id else None,
            action=action,
            action_hash=row.action_hash,
            explanation=row.explanation,
            exact_parameters=action.invocation.arguments,
            risk_level=RiskLevel(row.risk_level),
            expires_at=row.expires_at,
            eligible_approver_roles={UserRole(value) for value in row.eligible_roles},
            status=ConfirmationStatus(row.status),
            created_at=row.created_at,
        )
