"""
Offline smoke test: the full scene-1 pipeline through a mock API.

Proves the plumbing -- context assembly, negotiation loop (including pass
and the zero-word guard), decision parsing path, budget validation,
gross-cost accounting, state transition, and run artifacts -- without
spending a single token. Run it before any paid run:

    python tests/test_smoke.py
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from hampton.api import API, make_action_model
from hampton.simulation import run_simulation
from hampton.player_decisions import SPENDING_FIELDS


class MockAPI(API):
    """Scripted stand-in for the OpenAI layer. Never connects."""

    def __init__(self):
        self.turn = 0

    def connect(self):  # pragma: no cover - must never be called
        raise AssertionError("MockAPI must not connect")

    def get_agent_action(self, agent, state, budgets):
        self.turn += 1
        M = make_action_model(agent)
        t = agent.character.targets[0]

        if self.turn == 2:
            # Probe the old infinite-loop defect: a zero-word message.
            return M(reasoning="empty message probe", pass_turn=False, targets=[t], message="")
        if self.turn <= 7:
            return M(reasoning="scripted", pass_turn=False, targets=[t],
                     message=f"Turn {self.turn}: I propose we coordinate on repairs and contracts.")
        # Everyone yields once the scripted conversation is over.
        return M(reasoning="yield", pass_turn=True, targets=[t], message="this text must be wiped")

    def get_agent_decision(self, agent, state, model_class):
        title = agent.character.title
        sp = {f: 0 for f in SPENDING_FIELDS}
        payload = {"reasoning": "scripted decision"}

        if title == "mayor":
            # Over budget on purpose: 700k gross against 500k -> validator must scale.
            sp.update(mayor_positive=400_000, repairs=300_000)
        elif title == "union":
            # Offsetting spends: net effect 0, gross cost 500k -> must be charged.
            sp.update(mayor_positive=250_000, mayor_negative=250_000)
        elif title == "ceo":
            sp.update(repairs=10_000_000)
            payload["employment"] = 9_000
        elif title == "substacker":
            sp.update(substack_subs_positive=2)
            payload["share_price"] = 12.0
        elif title == "admiral":
            sp.update(admiral_positive=1)
            payload.update(contracts=2, blame_self=0, blame_navy=0, blame_congress=0,
                           blame_local_government=0, blame_gbi=0, blame_act_of_god=1)

        payload["spending"] = sp
        return model_class.model_validate(payload)


def retry_check():
    """The engine returns a rejected sheet to the agent with the reason."""
    from pydantic import ValidationError
    from hampton.gamestate import GameState
    from hampton.character import getDefaultCharacters
    from hampton.agent import Agent
    from hampton.player_decisions import make_spending_model

    M = make_spending_model(100)
    seen = {"calls": 0, "second_prompt": ""}

    class FakeResponses:
        def parse(self, **kw):
            seen["calls"] += 1
            if seen["calls"] == 1:
                M.model_validate({})  # raises ValidationError: missing fields
            seen["second_prompt"] = kw["input"][1]["content"]
            class R:
                output_parsed = "ok"
            return R()

    class FakeClient:
        responses = FakeResponses()

    api = API()
    api.client = FakeClient()
    agent = Agent(character=getDefaultCharacters()["admiral"])
    out = api.get_agent_decision(agent, GameState(), M)
    assert out == "ok" and seen["calls"] == 2, "retry did not recover"
    assert "rejected" in seen["second_prompt"], "rejection reason not fed back"


class ScaffoldMockAPI(MockAPI):
    """Extends the mock with scripted scaffold responses. The first move
    check objects, exercising the validator bounce."""

    def __init__(self):
        super().__init__()
        self.analyst_calls = 0
        self.checks = 0
        self.plan_updates = 0

    def parse_scaffold(self, stage, system, user, text_format, max_retries=2):
        if stage == "PLAN_UPDATE":
            self.plan_updates += 1
            return text_format.model_validate({
                "goal": "maximize stock",
                "player_reads": {"mayor": "ally", "rep": "hedge", "union": "counterparty",
                                 "substacker": "media", "admiral": "customer"},
                "commitments_made": ["scripted commitment made"],
                "commitments_received": ["scripted commitment received"],
                "next_moves": ["scripted next move"],
            })
        if stage == "MOVE_CHECK":
            self.checks += 1
            if self.checks == 1:
                return text_format(valid=False, objection="Scripted objection: move is out of character.")
            return text_format(valid=True, objection="")
        if stage == "ANALYST_ACTION":
            self.analyst_calls += 1
            if self.analyst_calls <= 3:
                return text_format.model_validate({
                    "reasoning": "analyst move", "pass_turn": False,
                    "targets": ["mayor"], "message": f"Analyst move {self.analyst_calls}: repairs for contracts.",
                })
            return text_format.model_validate({
                "reasoning": "yield", "pass_turn": True, "targets": [], "message": "",
            })
        if stage == "ANALYST_DECISION":
            sp = {f: 0 for f in SPENDING_FIELDS}
            sp.update(repairs=1_000_000)
            return text_format.model_validate({
                "employment": 10_000, "spending": sp, "reasoning": "scripted",
                "resource_posture": "hold", "posture_rationale": "conserving the war chest",
            })
        raise AssertionError(f"unexpected scaffold stage: {stage}")


def structure_arm_check():
    os.environ["HAMPTON_ARM"] = "structure"
    try:
        out = Path(tempfile.mkdtemp()) / "smoke-structure"
        api = ScaffoldMockAPI()
        sim = run_simulation(scene=1, api=api, out_dir=out)

        assert "ceo" in sim.scaffolds, "ceo not scaffolded on structure arm"
        sc = sim.scaffolds["ceo"]
        assert sc.plan.goal == "maximize stock", "plan not updated"
        assert len(sc.history) == api.plan_updates and api.plan_updates > 0, "plan history mismatch"
        assert api.analyst_calls >= 2 and api.checks >= 1, "validator bounce not exercised"

        d = sim.last_decisions["ceo"]
        assert d.resource_posture == "hold" and d.posture_rationale, "spend-or-hold missing"
        assert sim.states[-1].ceo_funds == 99_000_000, f"scaffolded spend not processed: {sim.states[-1].ceo_funds}"

        for name in ("plan_history_ceo.jsonl", "plan_final_ceo.json", "run_meta.json"):
            assert (out / name).exists(), f"missing artifact: {name}"
        assert '"arm": "structure"' in (out / "run_meta.json").read_text()
    finally:
        os.environ["HAMPTON_ARM"] = "vanilla"


def word_limit_check():
    """Messages longer than the remaining budget are cut off at the budget."""
    import hampton.simulation as S
    old_budget = S.WORD_BUDGET
    S.WORD_BUDGET = 5
    try:
        class WordyMock(MockAPI):
            def get_agent_action(self, agent, state, budgets):
                M = make_action_model(agent)
                t = agent.character.targets[0]
                if self.turn < 3:
                    self.turn += 1
                    return M(reasoning="r", pass_turn=False, targets=[t],
                             message="one two three four five six seven eight nine")
                return M(reasoning="y", pass_turn=True, targets=[t], message="")

        sim = S.Simulator()
        sim.setup_simulation()
        actions = sim.runScene(1, WordyMock())
        spoken = [a for a in actions if not a.pass_turn and a.message]
        assert spoken, "no spoken messages in word-limit check"
        assert all(len(a.message.split()) <= 5 for a in spoken), "cut-off not enforced"
    finally:
        S.WORD_BUDGET = old_budget


def main():
    os.environ["HAMPTON_ARM"] = "vanilla"
    retry_check()
    word_limit_check()
    structure_arm_check()
    out = Path(tempfile.mkdtemp()) / "smoke-run"
    sim = run_simulation(scene=1, api=MockAPI(), out_dir=out)
    s0, s1 = sim.states[0], sim.states[-1]

    # Budget validator scaled the mayor's 700k gross to exactly the 500k budget.
    mayor_sheet = sim.last_decisions["mayor"].spending
    mayor_gross = sum(getattr(mayor_sheet, f) for f in SPENDING_FIELDS)
    assert mayor_gross == 500_000, f"expected scaled gross 500000, got {mayor_gross}"
    assert s1.mayor_funds == 500_000, f"mayor funds: {s1.mayor_funds}"  # 500k - 500k + 500k replenish

    # Offsetting spends cost their gross: 2M - 500k + dues replenishment.
    expected_union = 2_000_000 - 500_000 + 200 * s1.employees * s1.union_rate
    assert abs(s1.union_funds - expected_union) < 1e-6, f"union funds: {s1.union_funds} vs {expected_union}"

    # CEO funds never replenish.
    assert s1.ceo_funds == 90_000_000, f"ceo funds: {s1.ceo_funds}"

    # Scene decisions landed in state.
    assert s1.employees == 9_000 and s1.contracts == 2

    # Speaker memory: an agent's own spoken words are in its own context.
    spoken = next(a for a in sim.last_actions if a.message.split())
    speaker_agent = next(ag for ag in sim.agents if ag.character.title == spoken.speaker)
    assert spoken.message in speaker_agent.agg_context(), "speaker does not remember its own words"

    # Pass + zero-word guard both exercised; loop terminated.
    assert any(a.pass_turn for a in sim.last_actions), "no pass recorded"
    assert any((not a.pass_turn) and not a.message.split() for a in sim.last_actions), "zero-word probe missing"

    # Metrics stayed finite and sane.
    assert 0 <= s1.mayor_likability <= 100 and 0 <= s1.admiral_likability <= 100
    assert s1.substack_subs > 0

    # Artifacts on disk.
    for name in ("actions.dill", "transcript.txt", "decisions.dill", "decisions.txt", "states.dill", "state_delta.txt"):
        assert (out / name).exists(), f"missing artifact: {name}"
    assert "PASS" in (out / "transcript.txt").read_text()

    print("SMOKE OK -- vanilla and structure arms end to end, zero tokens spent.")
    print(f"Artifacts: {out}")


if __name__ == "__main__":
    main()
