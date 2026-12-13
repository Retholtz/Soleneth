"""
core/trade_ledger.py - Persistent Game-Agnostic Trade Profit & Cost-Basis Ledger.

Tracks commodity/item purchases and sales in a per-game SQLite database
(`data/game_modules/<game_id>/trade_ledger.db`) so net profit = gross sale - cost basis
is computed accurately across single hops, multi-station loads, and sessions.
"""

from datetime import datetime, timezone
import os
import re
import sqlite3
import threading
import time
import uuid
from typing import Any, Dict, List, Optional

from core.logger import get_logger
from core.paths import user_data_path

logger = get_logger("TradeLedger")


def _format_commodity_display(raw_name: Any) -> str:
    s = str(raw_name or "").strip()
    if not s:
        return "Goods"
    if s == s.lower():
        return " ".join(part.capitalize() for part in s.replace("_", " ").split())
    return s


def _normalize_commodity_key(raw_name: Any) -> str:
    s = str(raw_name or "").strip().lower()
    return re.sub(r"[\s_]+", "", s)


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


class TradeLedger:
    """Thread-safe SQLite trade cost-basis and net-profit ledger for any game."""

    def __init__(
        self,
        game_id: str,
        db_path: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> None:
        self.game_id = str(game_id or "game").strip() or "game"
        self.session_id = str(session_id or uuid.uuid4().hex[:12])
        if db_path:
            self.db_path = str(db_path)
        else:
            safe_gid = re.sub(r"[^a-zA-Z0-9_-]+", "_", self.game_id).strip("_") or "game"
            self.db_path = user_data_path("data", "game_modules", safe_gid, "trade_ledger.db")

        parent = os.path.dirname(os.path.abspath(self.db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)

        self._lock = threading.Lock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS trade_transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    iso_ts TEXT NOT NULL DEFAULT '',
                    session_id TEXT NOT NULL DEFAULT '',
                    tx_type TEXT NOT NULL,
                    commodity TEXT NOT NULL,
                    commodity_display TEXT NOT NULL,
                    quantity INTEGER NOT NULL DEFAULT 0,
                    unit_price INTEGER NOT NULL DEFAULT 0,
                    total_amount INTEGER NOT NULL DEFAULT 0,
                    avg_cost_unit REAL NOT NULL DEFAULT 0.0,
                    cost_basis INTEGER NOT NULL DEFAULT 0,
                    net_profit INTEGER NOT NULL DEFAULT 0,
                    profit_per_unit INTEGER NOT NULL DEFAULT 0,
                    black_market INTEGER NOT NULL DEFAULT 0,
                    illegal_goods INTEGER NOT NULL DEFAULT 0,
                    stolen_goods INTEGER NOT NULL DEFAULT 0,
                    station TEXT NOT NULL DEFAULT '',
                    system TEXT NOT NULL DEFAULT ''
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cargo_cost_basis (
                    commodity TEXT PRIMARY KEY,
                    qty_tracked INTEGER NOT NULL DEFAULT 0,
                    avg_unit_cost REAL NOT NULL DEFAULT 0.0,
                    updated_at REAL NOT NULL DEFAULT 0.0
                )
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_trade_tx_ts ON trade_transactions(ts DESC)"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_trade_tx_session ON trade_transactions(session_id, tx_type)"
            )
            self._conn.commit()

    @staticmethod
    def _parse_ts(timestamp: str = "") -> tuple[float, str]:
        ts_str = str(timestamp or "").strip()
        if ts_str:
            try:
                iso = ts_str[:-1] + "+00:00" if ts_str.endswith("Z") else ts_str
                dt = datetime.fromisoformat(iso)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.timestamp(), dt.isoformat()
            except Exception:
                pass
        now_dt = datetime.now(timezone.utc)
        return now_dt.timestamp(), now_dt.isoformat()

    def record_buy(
        self,
        commodity: Any,
        count: Any,
        unit_price: Any,
        total_cost: Any = None,
        station: str = "",
        system: str = "",
        timestamp: str = "",
    ) -> Dict[str, Any]:
        """Records a commodity purchase and updates weighted-average cargo cost basis."""
        qty = max(0, _safe_int(count, 0))
        u_price = max(0, _safe_int(unit_price, 0))
        tot = _safe_int(total_cost, qty * u_price) if total_cost is not None else (qty * u_price)
        if qty > 0 and u_price <= 0 and tot > 0:
            u_price = int(round(tot / qty))

        comm_display = _format_commodity_display(commodity)
        comm_key = _normalize_commodity_key(comm_display) or "goods"
        ts_val, iso_str = self._parse_ts(timestamp)
        eff_unit = (float(tot) / float(qty)) if qty > 0 else float(u_price)

        with self._lock:
            self._conn.execute(
                """
                INSERT INTO trade_transactions (
                    ts, iso_ts, session_id, tx_type, commodity, commodity_display,
                    quantity, unit_price, total_amount, avg_cost_unit, cost_basis,
                    net_profit, profit_per_unit, black_market, illegal_goods, stolen_goods,
                    station, system
                ) VALUES (?, ?, ?, 'buy', ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0, 0, ?, ?)
                """,
                (
                    ts_val,
                    iso_str,
                    self.session_id,
                    comm_key,
                    comm_display,
                    qty,
                    u_price,
                    tot,
                    eff_unit,
                    tot,
                    str(station or "").strip(),
                    str(system or "").strip(),
                ),
            )
            if qty > 0:
                row = self._conn.execute(
                    "SELECT qty_tracked, avg_unit_cost FROM cargo_cost_basis WHERE commodity = ?",
                    (comm_key,),
                ).fetchone()
                old_qty = max(0, int(row["qty_tracked"])) if row else 0
                old_avg = max(0.0, float(row["avg_unit_cost"])) if row else 0.0
                new_qty = old_qty + qty
                new_avg = ((old_qty * old_avg) + float(tot)) / float(new_qty) if new_qty > 0 else eff_unit
                self._conn.execute(
                    """
                    INSERT INTO cargo_cost_basis (commodity, qty_tracked, avg_unit_cost, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(commodity) DO UPDATE SET
                        qty_tracked = excluded.qty_tracked,
                        avg_unit_cost = excluded.avg_unit_cost,
                        updated_at = excluded.updated_at
                    """,
                    (comm_key, new_qty, new_avg, ts_val),
                )
            self._conn.commit()

        return {
            "tx_type": "buy",
            "commodity": comm_key,
            "commodity_display": comm_display,
            "count": qty,
            "unit_price": u_price,
            "total_cost": tot,
            "station": str(station or "").strip(),
            "system": str(system or "").strip(),
        }

    def record_sell(
        self,
        commodity: Any,
        count: Any,
        unit_price: Any,
        total_sale: Any = None,
        avg_price_paid: Any = None,
        black_market: bool = False,
        illegal_goods: bool = False,
        stolen_goods: bool = False,
        station: str = "",
        system: str = "",
        timestamp: str = "",
    ) -> Dict[str, Any]:
        """Records a sale, computes cost basis + net profit, and updates session totals."""
        qty = max(0, _safe_int(count, 0))
        u_price = max(0, _safe_int(unit_price, 0))
        gross = _safe_int(total_sale, qty * u_price) if total_sale is not None else (qty * u_price)
        if qty > 0 and u_price <= 0 and gross > 0:
            u_price = int(round(gross / qty))

        comm_display = _format_commodity_display(commodity)
        comm_key = _normalize_commodity_key(comm_display) or "goods"
        ts_val, iso_str = self._parse_ts(timestamp)
        game_avg = max(0.0, _safe_float(avg_price_paid, 0.0))

        with self._lock:
            row = self._conn.execute(
                "SELECT qty_tracked, avg_unit_cost FROM cargo_cost_basis WHERE commodity = ?",
                (comm_key,),
            ).fetchone()
            tracked_qty = max(0, int(row["qty_tracked"])) if row else 0
            tracked_avg = max(0.0, float(row["avg_unit_cost"])) if row else 0.0

            if game_avg > 0.0:
                avg_cost = game_avg
                cost_basis = int(round(avg_cost * qty))
                cost_source = "game_avg_price_paid"
            elif tracked_avg > 0.0 and tracked_qty > 0:
                avg_cost = tracked_avg
                cost_basis = int(round(avg_cost * qty))
                cost_source = "ledger_cost_basis"
            else:
                avg_cost = 0.0
                cost_basis = 0
                cost_source = "mined_or_untracked"

            net_profit = gross - cost_basis
            profit_per_unit = int(round(net_profit / qty)) if qty > 0 else 0

            if row is not None and qty > 0:
                rem_qty = tracked_qty - qty
                if rem_qty <= 0:
                    self._conn.execute("DELETE FROM cargo_cost_basis WHERE commodity = ?", (comm_key,))
                else:
                    self._conn.execute(
                        "UPDATE cargo_cost_basis SET qty_tracked = ?, updated_at = ? WHERE commodity = ?",
                        (rem_qty, ts_val, comm_key),
                    )

            self._conn.execute(
                """
                INSERT INTO trade_transactions (
                    ts, iso_ts, session_id, tx_type, commodity, commodity_display,
                    quantity, unit_price, total_amount, avg_cost_unit, cost_basis,
                    net_profit, profit_per_unit, black_market, illegal_goods, stolen_goods,
                    station, system
                ) VALUES (?, ?, ?, 'sell', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts_val,
                    iso_str,
                    self.session_id,
                    comm_key,
                    comm_display,
                    qty,
                    u_price,
                    gross,
                    avg_cost,
                    cost_basis,
                    net_profit,
                    profit_per_unit,
                    1 if black_market else 0,
                    1 if illegal_goods else 0,
                    1 if stolen_goods else 0,
                    str(station or "").strip(),
                    str(system or "").strip(),
                ),
            )
            self._conn.commit()

            sess_row = self._conn.execute(
                """
                SELECT COALESCE(SUM(net_profit), 0) AS s_net, COUNT(*) AS s_cnt
                FROM trade_transactions
                WHERE session_id = ? AND tx_type = 'sell'
                """,
                (self.session_id,),
            ).fetchone()
            sess_net = int(sess_row["s_net"]) if sess_row else net_profit
            sess_cnt = int(sess_row["s_cnt"]) if sess_row else 1

        return {
            "tx_type": "sell",
            "commodity": comm_key,
            "commodity_display": comm_display,
            "count": qty,
            "unit_price": u_price,
            "total_sale": gross,
            "avg_cost_unit": round(avg_cost, 2),
            "cost_basis": cost_basis,
            "net_profit": net_profit,
            "profit_per_unit": profit_per_unit,
            "black_market": bool(black_market),
            "illegal_goods": bool(illegal_goods),
            "stolen_goods": bool(stolen_goods),
            "cost_source": cost_source,
            "station": str(station or "").strip(),
            "system": str(system or "").strip(),
            "session_net_profit": sess_net,
            "session_sales_count": sess_cnt,
        }

    def get_summary(
        self,
        since_hours: Optional[float] = None,
        session_only: bool = False,
        recent_limit: int = 10,
    ) -> Dict[str, Any]:
        """Returns aggregated spent, revenue, net profit, and recent trade transactions."""
        clauses: List[str] = []
        params: List[Any] = []
        if session_only:
            clauses.append("session_id = ?")
            params.append(self.session_id)
        if since_hours is not None and float(since_hours) > 0:
            cutoff = time.time() - (float(since_hours) * 3600.0)
            clauses.append("ts >= ?")
            params.append(cutoff)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = max(1, min(50, int(recent_limit or 10)))

        with self._lock:
            agg = self._conn.execute(
                f"""
                SELECT
                    COALESCE(SUM(CASE WHEN tx_type = 'buy' THEN total_amount ELSE 0 END), 0) AS total_spent,
                    COALESCE(SUM(CASE WHEN tx_type = 'sell' THEN total_amount ELSE 0 END), 0) AS total_revenue,
                    COALESCE(SUM(CASE WHEN tx_type = 'sell' THEN cost_basis ELSE 0 END), 0) AS total_cost_basis,
                    COALESCE(SUM(CASE WHEN tx_type = 'sell' THEN net_profit ELSE 0 END), 0) AS net_profit,
                    COALESCE(SUM(CASE WHEN tx_type = 'sell' AND black_market = 1 THEN net_profit ELSE 0 END), 0) AS bm_net_profit,
                    COALESCE(SUM(CASE WHEN tx_type = 'buy' THEN quantity ELSE 0 END), 0) AS tons_bought,
                    COALESCE(SUM(CASE WHEN tx_type = 'sell' THEN quantity ELSE 0 END), 0) AS tons_sold,
                    COALESCE(SUM(CASE WHEN tx_type = 'buy' THEN 1 ELSE 0 END), 0) AS buy_count,
                    COALESCE(SUM(CASE WHEN tx_type = 'sell' THEN 1 ELSE 0 END), 0) AS sell_count
                FROM trade_transactions
                {where_sql}
                """,
                tuple(params),
            ).fetchone()

            recent_rows = self._conn.execute(
                f"""
                SELECT iso_ts, tx_type, commodity_display, quantity, unit_price,
                       total_amount, cost_basis, net_profit, profit_per_unit,
                       black_market, station, system
                FROM trade_transactions
                {where_sql}
                ORDER BY ts DESC, id DESC
                LIMIT ?
                """,
                tuple(params + [lim]),
            ).fetchall()

        recent = [
            {
                "timestamp": str(r["iso_ts"] or ""),
                "type": str(r["tx_type"] or ""),
                "commodity": str(r["commodity_display"] or ""),
                "quantity": int(r["quantity"] or 0),
                "unit_price": int(r["unit_price"] or 0),
                "total_amount": int(r["total_amount"] or 0),
                "cost_basis": int(r["cost_basis"] or 0),
                "net_profit": int(r["net_profit"] or 0),
                "profit_per_unit": int(r["profit_per_unit"] or 0),
                "black_market": bool(r["black_market"]),
                "station": str(r["station"] or ""),
                "system": str(r["system"] or ""),
            }
            for r in recent_rows
        ]

        return {
            "game_id": self.game_id,
            "session_only": bool(session_only),
            "since_hours": since_hours,
            "total_spent": int(agg["total_spent"] or 0) if agg else 0,
            "total_revenue": int(agg["total_revenue"] or 0) if agg else 0,
            "total_cost_basis": int(agg["total_cost_basis"] or 0) if agg else 0,
            "net_profit": int(agg["net_profit"] or 0) if agg else 0,
            "black_market_net_profit": int(agg["bm_net_profit"] or 0) if agg else 0,
            "tons_bought": int(agg["tons_bought"] or 0) if agg else 0,
            "tons_sold": int(agg["tons_sold"] or 0) if agg else 0,
            "buy_count": int(agg["buy_count"] or 0) if agg else 0,
            "sell_count": int(agg["sell_count"] or 0) if agg else 0,
            "recent_transactions": recent,
        }

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass
