from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class BillingStore:
    """Local credit display + optional live xAI Management API prepaid balance."""

    def __init__(
        self,
        path: Path,
        *,
        management_key: str = "",
        team_id: str = "",
        seed_balance_usd: float | None = None,
    ):
        self.path = path
        self.management_key = (management_key or "").strip()
        self.team_id = (team_id or "").strip()
        self._lock = threading.RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._data: dict[str, Any] = {
            "balance_usd": None,
            "source": "none",
            "updated_at": None,
            "error": None,
            "team_id": self.team_id or None,
        }
        self._load()
        if not self.team_id and self._data.get("team_id"):
            self.team_id = str(self._data["team_id"])
        if self._data.get("balance_usd") is None and seed_balance_usd is not None:
            self.set_balance(float(seed_balance_usd), source="seed")

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._data.update(raw)
        except (json.JSONDecodeError, OSError):
            pass

    def _save(self) -> None:
        self.path.write_text(json.dumps(self._data, indent=2), encoding="utf-8")

    @property
    def live_ready(self) -> bool:
        return bool(self.management_key)

    def _snapshot_unlocked(self) -> dict[str, Any]:
        return {
            "balance_usd": self._data.get("balance_usd"),
            "source": self._data.get("source") or "none",
            "updated_at": self._data.get("updated_at"),
            "error": self._data.get("error"),
            "live_configured": self.live_ready,
            "team_id": self.team_id or self._data.get("team_id"),
            "currency": "USD",
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_unlocked()

    def set_balance(self, balance_usd: float, *, source: str = "manual") -> dict[str, Any]:
        with self._lock:
            self._data["balance_usd"] = round(float(balance_usd), 2)
            self._data["source"] = source
            self._data["updated_at"] = _utcnow()
            self._data["error"] = None
            if self.team_id:
                self._data["team_id"] = self.team_id
            self._save()
            return self._snapshot_unlocked()

    def _resolve_team_id(self, client: httpx.Client) -> str | None:
        if self.team_id:
            return self.team_id
        resp = client.get(
            "https://management-api.x.ai/auth/management-keys/validation",
            headers={"Authorization": f"Bearer {self.management_key}"},
        )
        if resp.status_code >= 400:
            logger.warning("management key validation failed: %s", resp.status_code)
            return None
        data = resp.json()
        tid = (data.get("teamId") or data.get("scopeId") or "").strip()
        if tid:
            self.team_id = tid
            with self._lock:
                self._data["team_id"] = tid
                self._save()
            return tid
        return None

    def refresh_if_stale(self, *, max_age_s: float = 45.0) -> dict[str, Any]:
        """Live-fetch when configured and cache is older than max_age_s."""
        if not self.management_key:
            return self.snapshot()
        with self._lock:
            updated = self._data.get("updated_at")
            source = self._data.get("source")
        if source == "xai_live" and updated:
            try:
                text = str(updated)
                if text.endswith("Z"):
                    text = text[:-1] + "+00:00"
                then = datetime.fromisoformat(text)
                if then.tzinfo is None:
                    then = then.replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - then.astimezone(timezone.utc)).total_seconds()
                if age < max_age_s:
                    return self.snapshot()
            except ValueError:
                pass
        return self.refresh_live()

    @staticmethod
    def _cents_to_usd(raw: Any) -> float:
        return abs(float(str(raw))) / 100.0

    def _balance_from_invoice_preview(
        self, client: httpx.Client, team_id: str
    ) -> float | None:
        """Match console 'credits remaining' = prepaid ledger minus period usage."""
        url = (
            f"https://management-api.x.ai/v1/billing/teams/"
            f"{team_id}/postpaid/invoice/preview"
        )
        resp = client.get(
            url,
            headers={"Authorization": f"Bearer {self.management_key}"},
        )
        if resp.status_code >= 400:
            return None
        core = (resp.json() or {}).get("coreInvoice") or {}
        prepaid = (core.get("prepaidCredits") or {}).get("val")
        used = (core.get("prepaidCreditsUsed") or {}).get("val")
        if prepaid is None:
            return None
        # Convention: prepaidCredits negative when credit remains; used also
        # negative for spend against prepaid. Remaining ~= |prepaid| + used.
        remaining_cents = abs(float(str(prepaid))) + float(str(used or 0))
        return max(0.0, remaining_cents) / 100.0

    def _balance_from_prepaid_ledger(
        self, client: httpx.Client, team_id: str
    ) -> float | None:
        url = (
            f"https://management-api.x.ai/v1/billing/teams/"
            f"{team_id}/prepaid/balance"
        )
        resp = client.get(
            url,
            headers={"Authorization": f"Bearer {self.management_key}"},
        )
        if resp.status_code >= 400:
            return None
        raw_val = ((resp.json() or {}).get("total") or {}).get("val")
        if raw_val is None:
            return None
        return self._cents_to_usd(raw_val)

    def refresh_live(self) -> dict[str, Any]:
        """Fetch prepaid balance from xAI Management API when configured."""
        if not self.management_key:
            snap = self.snapshot()
            snap["error"] = (
                "Live balance needs XAI_MANAGEMENT_KEY "
                "(console.x.ai → Settings → Management Keys)"
            )
            return snap

        try:
            with httpx.Client(timeout=20.0) as client:
                team_id = self._resolve_team_id(client)
                if not team_id:
                    with self._lock:
                        self._data["error"] = "could not resolve XAI team id from management key"
                        self._save()
                    return self.snapshot()

                balance_usd = self._balance_from_invoice_preview(client, team_id)
                source = "xai_live"
                if balance_usd is None:
                    balance_usd = self._balance_from_prepaid_ledger(client, team_id)
                    source = "xai_ledger"
                if balance_usd is None:
                    with self._lock:
                        self._data["error"] = "xAI billing endpoints returned no balance"
                        self._save()
                    return self.snapshot()

            return self.set_balance(balance_usd, source=source)
        except Exception as e:
            logger.warning("xAI balance refresh failed: %s", e)
            with self._lock:
                self._data["error"] = str(e)
                self._save()
            return self.snapshot()
