from __future__ import annotations

import base64
import json
import re
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, NamedTuple

from src.core.schemas import StatusOut
from src.core.liquidation_policy import fixed_liquidation_threshold, liquidation_breached, liquidation_threshold

if TYPE_CHECKING:
    from src.services.credential_store import CredentialStore


class AlertMessage(NamedTuple):
    key: str
    text: str


class AlertingService:
    def __init__(self, cooldown_sec: int) -> None:
        self.cooldown = timedelta(seconds=max(cooldown_sec, 0))
        self._last_sent_at: dict[str, datetime] = {}
        self._sticky_sent_keys: set[str] = set()

    def collect_alert_messages(self, status: StatusOut) -> list[str]:
        return [item.text for item in self.collect_pending_alerts(status)]

    def collect_pending_alerts(self, status: StatusOut) -> list[AlertMessage]:
        return self.collect_pending_alerts_for_liq_threshold(status, min_liq_distance_pct=None)

    def collect_pending_alerts_for_liq_threshold(
        self,
        status: StatusOut,
        min_liq_distance_pct: float | None,
    ) -> list[AlertMessage]:
        now = datetime.now(timezone.utc)
        messages: list[AlertMessage] = []

        for warning in self._non_liq_risk_warnings(status.risk.warnings):
            key = f"risk:{warning}"
            if self._is_due(key, now):
                messages.append(AlertMessage(key=key, text=f"RISK ALERT: {warning}"))

        for warning in self._build_liq_distance_warnings(status, min_liq_distance_pct):
            key = f"risk:{warning}"
            if self._is_due(key, now):
                messages.append(AlertMessage(key=key, text=f"RISK ALERT: {warning}"))

        for conn in status.connector_statuses:
            if conn.ok:
                continue
            error_text = (conn.error or "").strip()
            if self._should_skip_connector_alert(error_text):
                continue
            key = f"connector:{conn.exchange}:{error_text}"
            if self._is_due(key, now):
                messages.append(AlertMessage(key=key, text=f"CONNECTOR ALERT [{conn.exchange}]: {error_text}"))

        return messages

    def collect_pending_urgent_alerts(
        self,
        status: StatusOut,
        *,
        min_liq_distance_pct: float,
        max_abs_net_delta_usd: float,
    ) -> list[AlertMessage]:
        now = datetime.now(timezone.utc)
        messages: list[AlertMessage] = []

        net_delta = float(status.risk.net_delta_usd)
        if abs(net_delta) > max_abs_net_delta_usd:
            key = "urgent:net_delta"
            if self._is_due(key, now):
                messages.append(
                    AlertMessage(
                        key=key,
                        text=(
                            f"🚨 URGENT DELTA: net delta {net_delta:.2f} USD exceeds "
                            f"{max_abs_net_delta_usd:.2f} USD"
                        ),
                    )
                )

        for account in status.accounts:
            for position in account.positions:
                if position.liquidation_price is None or position.mark_price <= 0:
                    continue
                if position.side == "long":
                    distance = (position.mark_price - position.liquidation_price) / position.mark_price * 100
                else:
                    distance = (position.liquidation_price - position.mark_price) / position.mark_price * 100
                # Fixed FX/XAU boundaries apply across venues and both sides.
                threshold = liquidation_threshold(position.symbol, min_liq_distance_pct)
                if distance >= threshold:
                    continue
                key = f"urgent:liquidation:{position.exchange}:{position.symbol}:{position.side}"
                if self._is_due(key, now):
                    messages.append(
                        AlertMessage(
                            key=key,
                            text=(
                                f"🚨 URGENT LIQUIDATION: {position.exchange} {position.symbol} "
                                f"({position.side}) distance {distance:.2f}% is below "
                                f"{threshold:.2f}%"
                            ),
                        )
                    )

        return messages

    def collect_pending_token_expiry_alerts(
        self,
        credential_store: CredentialStore,
        *,
        now: datetime | None = None,
        warning_window: timedelta = timedelta(hours=24),
    ) -> list[AlertMessage]:
        effective_now = now or datetime.now(timezone.utc)
        messages: list[AlertMessage] = []

        for entry in credential_store.list_configured_exchanges():
            if entry.get("base_exchange") != "variational" or not entry.get("enabled"):
                continue
            exchange_ref = str(entry.get("exchange") or "").strip().lower()
            from src.services.variational_sessions import SessionError, VariationalSessions

            sessions = VariationalSessions(credential_store)
            try:
                # Read only: bot alert collection must never block on refresh I/O.
                raw_token = sessions.token(exchange_ref, refresh=False)
                managed = sessions.path(exchange_ref).exists()
            except SessionError:
                key = f"token:{exchange_ref}:session-unavailable"
                if key not in self._sticky_sent_keys:
                    messages.append(AlertMessage(key, f"TOKEN SESSION UNAVAILABLE [{exchange_ref}]: check the session keeper and reimport if needed."))
                continue
            self._sticky_sent_keys.discard(f"token:{exchange_ref}:session-unavailable")
            expires_at = self._decode_jwt_expiry(raw_token)
            if expires_at is None:
                continue

            exp_ts = int(expires_at.timestamp())
            exp_utc = expires_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
            remaining = expires_at - effective_now
            expiring_key = f"token:{exchange_ref}:expiring:{exp_ts}"
            expired_key = f"token:{exchange_ref}:expired:{exp_ts}"

            if remaining <= timedelta(0):
                self._sticky_sent_keys.discard(expiring_key)
                if expired_key not in self._sticky_sent_keys:
                    messages.append(
                        AlertMessage(
                            key=expired_key,
                            text=f"TOKEN EXPIRED [{exchange_ref}]: Variational vr-token expired at {exp_utc}. Update the token in the bot.",
                        )
                    )
                continue

            self._sticky_sent_keys.discard(expired_key)
            # Renewal starts at 150s; the 60s keeper poll needs a grace window.
            # Warn only for a stalled session at <=30s, not normal renewal eligibility.
            effective_window = min(warning_window, timedelta(seconds=30)) if managed else warning_window
            if remaining <= effective_window and expiring_key not in self._sticky_sent_keys:
                hours_left = int(remaining.total_seconds() // 3600)
                minutes_left = int((remaining.total_seconds() % 3600) // 60)
                messages.append(
                    AlertMessage(
                        key=expiring_key,
                        text=(
                            f"TOKEN EXPIRING [{exchange_ref}]: Variational vr-token expires at {exp_utc} "
                            f"(in {hours_left}h {minutes_left}m)."
                        ),
                    )
                )

        return messages

    def _non_liq_risk_warnings(self, warnings: list[str]) -> list[str]:
        return [warning for warning in warnings if self._parse_liq_warning_threshold(warning) is None]

    def _build_liq_distance_warnings(self, status: StatusOut, min_liq_distance_pct: float | None) -> list[str]:
        threshold = float(min_liq_distance_pct) if min_liq_distance_pct is not None else self._default_liq_threshold(status)
        warnings: list[tuple[float, str, float]] = []
        for account in status.accounts:
            for position in account.positions:
                if position.liquidation_price is None or position.mark_price <= 0:
                    continue
                if position.side == "long":
                    dist = (position.mark_price - position.liquidation_price) / position.mark_price * 100
                else:
                    dist = (position.liquidation_price - position.mark_price) / position.mark_price * 100
                if liquidation_breached(position.symbol, dist, threshold):
                    context = f"{position.exchange} {position.symbol} ({position.side})"
                    warnings.append((dist, context, liquidation_threshold(position.symbol, threshold)))
        if warnings:
            return [
                f"Min liquidation distance {dist:.2f}% <= threshold {effective:.2f}% for {context}"
                for dist, context, effective in sorted(warnings, key=lambda item: item[0])
            ]
        fallback_warnings: list[str] = []
        for warning in status.risk.warnings:
            parsed_threshold = self._parse_liq_warning_threshold(warning)
            if parsed_threshold is None:
                continue
            # Old backend/cache warnings must not resurrect generic FX/XAU thresholds.
            parsed = re.search(r"Min liquidation distance ([+-]?[0-9.]+)% .* for \S+ (\S+) \(", warning)
            if parsed and fixed_liquidation_threshold(parsed[2]) is not None:
                if liquidation_breached(parsed[2], float(parsed[1]), threshold):
                    effective = liquidation_threshold(parsed[2], threshold)
                    fallback_warnings.append(self._rewrite_liq_warning_threshold(warning, effective))
                continue
            if status.risk.min_liq_distance_pct is not None and float(status.risk.min_liq_distance_pct) <= threshold:
                fallback_warnings.append(self._rewrite_liq_warning_threshold(warning, threshold))
        return fallback_warnings

    def _default_liq_threshold(self, status: StatusOut) -> float:
        thresholds = [
            value for value in (self._parse_liq_warning_threshold(warning) for warning in status.risk.warnings) if value is not None
        ]
        if thresholds:
            return thresholds[0]
        if status.risk.min_liq_distance_pct is not None:
            return float(status.risk.min_liq_distance_pct)
        return 12.0

    def _parse_liq_warning_threshold(self, warning: str) -> float | None:
        match = re.search(r"Min liquidation distance .* <= threshold ([0-9]+(?:\.[0-9]+)?)%", warning)
        if match is None:
            return None
        return float(match.group(1))

    def _rewrite_liq_warning_threshold(self, warning: str, threshold: float) -> str:
        return re.sub(
            r"(<= threshold )([0-9]+(?:\.[0-9]+)?)(%)",
            lambda match: f"{match.group(1)}{threshold:.2f}{match.group(3)}",
            warning,
            count=1,
        )

    def _should_skip_connector_alert(self, error_text: str) -> bool:
        normalized = error_text.lower()
        return "not configured" in normalized or "credentials are not configured" in normalized

    @staticmethod
    def _decode_jwt_expiry(raw_token: str) -> datetime | None:
        try:
            parts = raw_token.split(".")
            if len(parts) < 2:
                return None
            payload = parts[1] + ("=" * (-len(parts[1]) % 4))
            decoded = json.loads(base64.urlsafe_b64decode(payload).decode("utf-8"))
            exp = int(decoded.get("exp"))
            return datetime.fromtimestamp(exp, tz=timezone.utc)
        except Exception:
            return None

    def mark_sent(self, key: str, sent_at: datetime | None = None) -> None:
        self._last_sent_at[key] = sent_at or datetime.now(timezone.utc)
        if key.startswith("token:"):
            self._sticky_sent_keys.add(key)

    def _is_due(self, key: str, now: datetime) -> bool:
        prev = self._last_sent_at.get(key)
        if prev and now - prev < self.cooldown:
            return False
        return True
