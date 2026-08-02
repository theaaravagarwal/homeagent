"""Best-effort redaction before data reaches logs, audits, or models."""

import re
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar


class Redactor:
    REDACTED = "[REDACTED]"
    _patterns = (
        re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE),
        re.compile(r"(?<!\d)(?:\+?1[-.\s]?)?(?:\(?\d{3}\)?[-.\s]?)\d{3}[-.\s]?\d{4}(?!\d)"),
        re.compile(r"\b(?:sk|pk|api|token|bearer)[-_][A-Za-z0-9_-]{12,}\b", re.IGNORECASE),
        re.compile(
            r"(?i)\b(password|passwd|pwd|api[_-]?key|access[_-]?token|refresh[_-]?token)\s*[:=]\s*[^\s,;]+"
        ),
        re.compile(r"(?i)\b(?:alarm|security)\s*(?:code|pin)\s*[:=]?\s*\d{3,10}\b"),
        re.compile(r"\b(?:\d[ -]*?){13,19}\b"),
        re.compile(
            r"\b\d{1,5}\s+[A-Za-z0-9.'-]+(?:\s+[A-Za-z0-9.'-]+){0,4}\s+(?:Street|St|Avenue|Ave|Road|Rd|Lane|Ln|Drive|Dr|Boulevard|Blvd)\b",
            re.IGNORECASE,
        ),
    )
    _sensitive_fields: ClassVar[set[str]] = {
        "password",
        "passwd",
        "token",
        "access_token",
        "refresh_token",
        "api_key",
        "secret",
        "alarm_code",
        "pin",
        "private_key",
        "embedding",
        "encrypted_embedding",
        "encrypted_payload",
        "export_key",
        "export_key_base64",
        "email",
        "email_address",
        "phone",
        "phone_number",
        "street_address",
        "address",
        "ssn",
        "full_name",
    }

    def redact_text(self, value: str) -> tuple[str, int]:
        count = 0
        result = value
        for pattern in self._patterns:
            result, replacements = pattern.subn(self.REDACTED, result)
            count += replacements
        return result, count

    def redact(self, value: Any) -> tuple[Any, int]:
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, Mapping):
            result: dict[str, Any] = {}
            total = 0
            for key, item in value.items():
                if str(key).lower() in self._sensitive_fields:
                    result[str(key)] = self.REDACTED
                    total += 1
                else:
                    result[str(key)], found = self.redact(item)
                    total += found
            return result, total
        if isinstance(value, Sequence) and not isinstance(value, bytes | bytearray):
            result_list: list[Any] = []
            total = 0
            for item in value:
                cleaned, found = self.redact(item)
                result_list.append(cleaned)
                total += found
            return result_list, total
        return value, 0
