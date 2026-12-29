"""
Comprehensive Audit Gate K Test Suite: Paper Trading & Alert System.
Validates live order lifecycle, stop-loss / target exits, automated 15:15 EOD square-offs,
and Telegram notification dispatch formatting.
"""

from datetime import datetime
import pytz
import pytest

from strategy.paper_trader import PaperTrader
from strategy.signal_generator import SignalGenerator, Signal
from strategy.risk_manager import RiskManager
from notifications.telegram_bot import TelegramNotifier

IST = pytz.timezone("Asia/Kolkata")


class TestPaperTradingAuditGate:
    """Audit Gate K: Verifies paper order lifecycle and alerting."""

    @pytest.fixture
    def setup_paper_trader(self):
        risk_mgr = RiskManager(max_risk_per_trade_pct=1.5)
        sig_gen = SignalGenerator(risk_manager=risk_mgr)
        trader = PaperTrader(
            signal_generator=sig_gen,
            risk_manager=risk_mgr,
            initial_capital=500000.0,
            lot_size=25,
            slippage_pct=0.05
        )
        return trader

    def test_paper_trader_target_hit(self, setup_paper_trader):
        trader = setup_paper_trader
        t1 = datetime(2026, 9, 4, 10, 0, tzinfo=IST)

        signal = Signal(
            symbol="NIFTY",
            direction="BULLISH",
            confluence_score=4,
            confluences_triggered=["Futures Long Buildup", "PCR 1.2"],
            entry_price=24500.0,
            stop_loss=24400.0,
            target_1=24600.0,
            target_2=24700.0,
            risk_reward_ratio=1.5,
            recommended_strategy={"strategy_name": "Bull Call Spread", "risk_profile": "Defined max loss"},
            position_size={"lots": 2, "quantity": 50, "risk_pct": 1.0},
            is_actionable=True,
            timestamp=t1
        )

        # 1. Cycle 1: Position opened at 24500
        res1 = trader.process_cycle(underlying="NIFTY", current_spot=24500.0, signal=signal, timestamp=t1)
        assert res1["open_positions"] == 1
        assert len(res1["events"]) == 1
        assert res1["events"][0]["event"] == "POSITION_OPENED"

        # 2. Cycle 2: Spot rises to 24610 >= target 1 (24600) -> Closed with profit
        t2 = datetime(2026, 9, 4, 10, 15, tzinfo=IST)
        res2 = trader.process_cycle(underlying="NIFTY", current_spot=24610.0, signal=None, timestamp=t2)
        assert res2["open_positions"] == 0
        assert res2["closed_trades_count"] == 1
        assert res2["events"][0]["event"] == "POSITION_CLOSED"

        trade = res2["events"][0]["trade"]
        assert trade["exit_reason"] == "TARGET_1"
        assert trade["net_pnl"] > 0
        assert trader.current_capital > trader.initial_capital

    def test_paper_trader_stop_loss(self, setup_paper_trader):
        trader = setup_paper_trader
        t1 = datetime(2026, 9, 4, 11, 0, tzinfo=IST)

        signal = Signal(
            symbol="NIFTY",
            direction="BULLISH",
            confluence_score=3,
            confluences_triggered=["PCR 1.1"],
            entry_price=24500.0,
            stop_loss=24400.0,
            target_1=24650.0,
            target_2=24750.0,
            risk_reward_ratio=1.5,
            recommended_strategy={"strategy_name": "Bull Call Spread", "risk_profile": "Defined max loss"},
            position_size={"lots": 2, "quantity": 50, "risk_pct": 1.0},
            is_actionable=True,
            timestamp=t1
        )

        trader.process_cycle(underlying="NIFTY", current_spot=24500.0, signal=signal, timestamp=t1)
        assert len(trader.open_positions) == 1

        # Spot crashes to 24380 <= stop loss (24400)
        t2 = datetime(2026, 9, 4, 11, 15, tzinfo=IST)
        res = trader.process_cycle(underlying="NIFTY", current_spot=24380.0, signal=None, timestamp=t2)
        assert len(trader.open_positions) == 0
        assert len(trader.closed_trades) == 1

        trade = trader.closed_trades[0]
        assert trade["exit_reason"] == "STOP_LOSS"
        assert trade["net_pnl"] < 0

    def test_paper_trader_eod_square_off(self, setup_paper_trader):
        trader = setup_paper_trader
        t1 = datetime(2026, 9, 4, 14, 0, tzinfo=IST)

        signal = Signal(
            symbol="NIFTY",
            direction="BULLISH",
            confluence_score=4,
            confluences_triggered=["Long Buildup"],
            entry_price=24500.0,
            stop_loss=24300.0,
            target_1=24800.0,
            target_2=24900.0,
            risk_reward_ratio=1.5,
            recommended_strategy={"strategy_name": "Bull Call Spread", "risk_profile": "Defined max loss"},
            position_size={"lots": 1, "quantity": 25, "risk_pct": 0.8},
            is_actionable=True,
            timestamp=t1
        )
        trader.process_cycle(underlying="NIFTY", current_spot=24500.0, signal=signal, timestamp=t1)
        assert len(trader.open_positions) == 1

        # Time reaches 15:15 IST -> Automatic Square-off enforced
        t_eod = datetime(2026, 9, 4, 15, 15, tzinfo=IST)
        res = trader.process_cycle(underlying="NIFTY", current_spot=24530.0, signal=None, timestamp=t_eod)

        assert len(trader.open_positions) == 0
        assert len(trader.closed_trades) == 1
        assert trader.closed_trades[0]["exit_reason"] == "EOD_SQUARE_OFF"

    def test_telegram_notifier_formatting(self):
        bot = TelegramNotifier()  # Unconfigured mode -> simulates dispatch cleanly

        signal = Signal(
            symbol="NIFTY",
            direction="BULLISH",
            confluence_score=4,
            confluences_triggered=["Futures Long Buildup", "PCR 1.25", "OI Put Wall Support"],
            entry_price=24520.0,
            stop_loss=24420.0,
            target_1=24670.0,
            target_2=24770.0,
            risk_reward_ratio=1.5,
            recommended_strategy={"strategy_name": "Bull Call Spread"},
            position_size={"lots": 2, "risk_pct": 1.0},
            is_actionable=True,
            timestamp=datetime.now()
        )

        assert bot.send_signal_alert(signal) is True
        assert bot.send_trade_closed_alert({
            "symbol": "NIFTY",
            "exit_reason": "TARGET_1",
            "strategy": "Bull Call Spread",
            "exit_price": 24670.0,
            "net_pnl": 3750.0
        }) is True
        assert bot.send_risk_alert("KILL_SWITCH_ENGAGED", "Daily loss limit reached") is True
        assert bot.send_daily_summary({
            "date": "2026-09-04",
            "total_trades": 2,
            "wins": 2,
            "losses": 0,
            "total_pnl": 5800.0,
            "capital": 505800.0
        }) is True

    def test_opened_position_includes_strategy_name(self, setup_paper_trader):
        trader = setup_paper_trader
        t1 = datetime(2026, 12, 7, 13, 27, tzinfo=IST)
        signal = Signal(
            symbol="BANKNIFTY",
            direction="BULLISH",
            confluence_score=4,
            confluences_triggered=["Long Buildup"],
            entry_price=63861.95,
            stop_loss=63661.95,
            target_1=64000.0,
            target_2=64200.0,
            risk_reward_ratio=1.5,
            recommended_strategy={"strategy_name": "Bull Call Spread", "strategy_type": "Debit Spread"},
            position_size={"lots": 1, "quantity": 30, "risk_pct": 1.0},
            is_actionable=True,
            timestamp=t1
        )
        res = trader.process_cycle(underlying="BANKNIFTY", current_spot=63861.95, signal=signal, timestamp=t1)
        pos = res["events"][0]["position"]
        assert pos["strategy_name"] == "Bull Call Spread"
        assert pos["product"] == "F&O OPTIONS SPREAD"

    def test_hard_rupee_stop_loss_bearish_debit_spread_directionality(self, setup_paper_trader):
        trader = setup_paper_trader
        trader.angel_session = object()  # Enable MTM branch
        t1 = datetime(2026, 11, 23, 10, 0, tzinfo=IST)
        trader.open_positions.append({
            "symbol": "NIFTY",
            "direction": "BEARISH",
            "strategy_name": "Bear Put Spread",
            "entry_price": 25500.0,
            "initial_stop_loss": 25600.0,
            "stop_loss": 25600.0,
            "target_1": 25300.0,
            "lots": 1,
            "lotsize": 65,
            "quantity": 65,
            "entry_time": t1.isoformat(),
            "entry_premium_info": {
                "net_debit": 80.0,
                "lotsize": 65,
                "leg_details": [
                    {"strike": 25500.0, "option_type": "PE", "action": "BUY", "fill_price": 200.0},
                    {"strike": 25300.0, "option_type": "PE", "action": "SELL", "fill_price": 120.0},
                ],
            },
        })

        # Case 1: Bear Put spread widens in our favor (curr_debit=110 > entry_debit=80 -> +1950 profit!)
        # Must NOT trigger HARD_RUPEE_STOP_LOSS
        trader._get_spread_premium = lambda legs, sym, is_closing=True: {
            "net_debit": 110.0,
            "leg_details": [
                {"strike": 25500.0, "option_type": "PE", "action": "BUY", "fill_price": 250.0},
                {"strike": 25300.0, "option_type": "PE", "action": "SELL", "fill_price": 140.0},
            ],
        }
        res_profit = trader.process_cycle(underlying="NIFTY", current_spot=25420.0, signal=None, timestamp=t1)
        assert res_profit["open_positions"] == 1
        assert len(res_profit["events"]) == 0

        # Case 2: Bear Put spread narrows against us (curr_debit=60 < entry_debit=80 -> -1300 loss > 750!)
        # MUST trigger HARD_RUPEE_STOP_LOSS
        trader._get_spread_premium = lambda legs, sym, is_closing=True: {
            "net_debit": 60.0,
            "leg_details": [
                {"strike": 25500.0, "option_type": "PE", "action": "BUY", "fill_price": 150.0},
                {"strike": 25300.0, "option_type": "PE", "action": "SELL", "fill_price": 90.0},
            ],
        }
        res_loss = trader.process_cycle(underlying="NIFTY", current_spot=25520.0, signal=None, timestamp=t1)
        assert res_loss["open_positions"] == 0
        assert res_loss["events"][0]["trade"]["exit_reason"] == "HARD_RUPEE_STOP_LOSS"
        assert res_loss["events"][0]["trade"]["net_pnl"] < 0

    def test_blocks_duplicate_open_position_same_underlying(self, setup_paper_trader):
        trader = setup_paper_trader
        t1 = datetime(2026, 9, 4, 10, 0, tzinfo=IST)
        sig = Signal(
            symbol="BANKNIFTY",
            direction="BEARISH",
            confluence_score=5,
            confluences_triggered=["PCR", "Max Pain"],
            entry_price=62700.0,
            stop_loss=62800.0,
            target_1=62500.0,
            target_2=62300.0,
            risk_reward_ratio=2.0,
            recommended_strategy={"strategy_name": "Bear Put Spread", "strategy_type": "Debit Spread"},
            position_size={"lots": 1, "quantity": 30, "risk_pct": 1.0},
            is_actionable=True,
            timestamp=t1,
        )
        res1 = trader.process_cycle(underlying="BANKNIFTY", current_spot=62700.0, signal=sig, timestamp=t1)
        assert res1["open_positions"] == 1

        t2 = datetime(2026, 9, 4, 10, 15, tzinfo=IST)
        res2 = trader.process_cycle(underlying="BANKNIFTY", current_spot=62680.0, signal=sig, timestamp=t2)
        assert res2["open_positions"] == 1
        assert len(res2["events"]) == 0
