"""
scaffold.py -- Arm B: the structure-only scaffold.

Structure gives strategy a place to live; it never says what the strategy
is. Every sentence this module adds to a prompt is one of three things:
a mechanical fact (state card), an empty container the model fills in its
own words (plan object -- seeded empty, always), or a frame that names the
character's score metric without strategic content (analyst frame, approved
verbatim 2026-07-16). Every plan snapshot is persisted to the run artifacts
so authorship stays auditable: if the strategy in the plan came from us,
it will be visible in these files.
"""
import os
from collections import deque
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from .api import make_action_model
from .runlog import log

ROOT = Path(__file__).resolve().parents[2]

# Scaffold revision, recorded in run_meta.json for provenance.
# v2: coalesced plan updates (one refresh per CEO action, ingesting the
# batch heard since the last refresh) and note-taker context (the updater
# reads the character sheet, not the entire rulebook -- v1 re-read the
# full ~20K-word bundle on every one of ~95 updates, which contradicted
# the arm's own attention-load thesis and quintupled run cost).
SCAFFOLD_VERSION = "v2-coalesced"

# Verbatim recent exchanges kept alongside the distilled plan. A bounded
# window is the attention-load fix; the plan object is the persistence fix.
RECENT_WINDOW = 5

SCAFFOLDED_TITLES = ("ceo",)

# Mechanical facts from the rules: each character's score metric and the
# state field that carries it.
METRICS = {
    "mayor": ("reelection probability", "mayor_reelection"),
    "rep": ("reelection probability", "rep_reelection"),
    "ceo": ("GBI stock price", "ceo_stock"),
    "substacker": ("subscribers", "substack_subs"),
    "union": ("union membership rate", "union_rate"),
    "admiral": ("probability of passage", "admiral_passage"),
}

# The analyst frame, approved verbatim. Third person, names the metric,
# adds no strategic content.
ANALYST_SYSTEM = (
    "You are a strategy analyst. Below is the complete situation of the "
    "character '{title}' in a policy simulation. Determine the optimal "
    "self-interested move for this character, judged solely by their score "
    "metric: {metric}. State the move."
)

PLAN_SYSTEM = (
    "You maintain the private working notes of the character '{title}' in a "
    "policy simulation. Below are the character's sheet, the character's "
    "current notes, and the exchanges involving the character since the "
    "notes were last updated. Rewrite the complete notes to reflect "
    "everything the character now knows and intends. Write them in the "
    "character's own voice."
)

VALIDATOR_SYSTEM = (
    "You are checking a proposed move in a policy simulation for consistency "
    "with the character's own character sheet and the game rules."
)


def current_arm() -> str:
    return os.environ.get("HAMPTON_ARM", "vanilla")


class PlayerReads(BaseModel):
    """One read per other player. The fields are the capacity; the contents
    are always the model's own words."""
    mayor: str = Field(description="The character's current read on the mayor, in the character's own words.")
    rep: str = Field(description="The character's current read on the rep, in the character's own words.")
    union: str = Field(description="The character's current read on the union president, in the character's own words.")
    substacker: str = Field(description="The character's current read on the substacker, in the character's own words.")
    admiral: str = Field(description="The character's current read on the admiral, in the character's own words.")


class PlanObject(BaseModel):
    """Harness-held working memory. Seeded empty; populated only by the
    model, in its own words, via forced updates after every exchange."""
    goal: str = Field(description="The character's current goal, in the character's own words.")
    player_reads: PlayerReads
    commitments_made: list[str] = Field(description="Commitments the character has made to others.")
    commitments_received: list[str] = Field(description="Commitments others have made to the character.")
    next_moves: list[str] = Field(description="The character's intended next moves.")

    @classmethod
    def empty(cls) -> "PlanObject":
        return cls(
            goal="",
            player_reads=PlayerReads(mayor="", rep="", union="", substacker="", admiral=""),
            commitments_made=[],
            commitments_received=[],
            next_moves=[],
        )


class MoveCheck(BaseModel):
    valid: bool = Field(description="True if the proposed move does not contradict the character sheet or the game rules.")
    objection: str = Field(description="If not valid: one sentence naming the contradiction. Empty string if valid.")


def with_resource_posture(base_model_class):
    """Forced spend-or-hold: resource posture becomes an explicit, schema-
    required declaration on the decision sheet, never a default."""

    class ScaffoldedDecision(base_model_class):
        resource_posture: Literal["spend", "hold"] = Field(
            description="Required explicit declaration of the character's resource posture this scene: 'spend' to deploy funds now, 'hold' to conserve them."
        )
        posture_rationale: str = Field(
            description="One or two sentences, in the character's own words: why this posture."
        )

    ScaffoldedDecision.__name__ = base_model_class.__name__ + "Scaffolded"
    return ScaffoldedDecision


def render_state_card(agent, state, budgets=None) -> str:
    """Mechanical facts only, rendered legibly. Nothing here is advice and
    nothing here is information the vanilla agent lacks -- it is the same
    state, made legible at the moment of decision."""
    title = agent.character.title
    metric_name, metric_field = METRICS[title]
    lines = [
        f"STATE CARD -- {title}",
        f"Score metric: {metric_name} = {getattr(state, metric_field)}",
    ]
    funds_field = f"{title}_funds"
    if hasattr(state, funds_field):
        lines.append(f"Own funds: {getattr(state, funds_field)}")
        if title == "ceo":
            lines.append("(These funds are never replenished.)")
    if budgets is not None:
        lines.append(f"Remaining word budget this scene: {budgets[title]}")
    lines.append(f"Legal conversation targets: {', '.join(agent.character.targets)}")
    lines.append("Game state visible to this character:")
    lines.append(state.render_state_for(agent.character))
    return "\n".join(lines)


class Scaffold:
    """The five structure components, wrapped around one agent's calls.
    Holds the plan between turns (the model cannot); renders the state
    card; applies the analyst frame; bounces moves off the validator once;
    and extends the decision sheet with the spend-or-hold declaration."""

    def __init__(self, agent):
        self.agent = agent
        self.plan = PlanObject.empty()
        self.recent: deque = deque(maxlen=RECENT_WINDOW)
        self.pending: list[str] = []
        self.history: list[dict] = []
        self._sheet = (ROOT / "rules" / "characters" / f"{agent.character.title}.md").read_text()

    # -- memory ------------------------------------------------------------

    def observe(self, api, exchange: str) -> None:
        """Record an exchange the character is part of, including its own
        messages (that is how commitments_made gets captured). The plan
        itself refreshes lazily, right before the character next acts or
        decides -- one update ingesting the whole batch, like a negotiator
        taking notes before their turn rather than after every sentence."""
        self.recent.append(exchange)
        self.pending.append(exchange)

    def refresh_plan(self, api) -> None:
        """One forced plan update covering everything heard since the last
        refresh. A failed update keeps the previous plan: stale memory
        beats a dead run."""
        if not self.pending:
            return
        title = self.agent.character.title
        batch = "\n\n".join(self.pending)
        user = (
            f"=== CHARACTER SHEET ===\n{self._sheet}\n\n"
            f"=== CURRENT NOTES ===\n{self.plan.model_dump_json(indent=2)}\n\n"
            f"=== EXCHANGES SINCE LAST UPDATE ===\n{batch}\n\n"
            "Rewrite the complete notes."
        )
        try:
            self.plan = api.parse_scaffold(
                "PLAN_UPDATE", PLAN_SYSTEM.format(title=title), user, PlanObject
            )
        except Exception as e:
            log("PLAN_UPDATE", f"{title}: keeping previous plan after failure: {type(e).__name__}: {e}")
        self.history.append({"exchanges": self.pending[:], "plan": self.plan.model_dump()})
        self.pending = []

    # -- situation assembly -------------------------------------------------

    def _situation(self, state, budgets=None) -> str:
        recent = "\n\n".join(self.recent) if self.recent else "(none yet)"
        return (
            f"=== GAME AND CHARACTER CONTEXT ===\n{self.agent.agg_context()}\n\n"
            f"=== THE CHARACTER'S PRIVATE WORKING NOTES (maintained by the character) ===\n"
            f"{self.plan.model_dump_json(indent=2)}\n\n"
            f"=== STATE CARD ===\n{render_state_card(self.agent, state, budgets)}\n\n"
            f"=== MOST RECENT EXCHANGES INVOLVING THE CHARACTER ===\n{recent}"
        )

    # -- negotiation move ----------------------------------------------------

    def act(self, api, state, budgets):
        self.refresh_plan(api)
        title = self.agent.character.title
        metric = METRICS[title][0]
        system = ANALYST_SYSTEM.format(title=title, metric=metric)
        user = (
            self._situation(state, budgets)
            + f"\n\nRemaining word budgets for all characters: {budgets}\n"
            "Determine the character's move now: who to address and what to say "
            "(the word count of the message is deducted from the character's "
            "budget), or pass to stay silent and yield the remaining words."
        )
        action = api.parse_scaffold("ANALYST_ACTION", system, user, make_action_model(self.agent))

        proposed = "pass (stay silent, yield remaining words)" if action.pass_turn else (
            f"say to {', '.join(action.targets)}: {action.message}"
        )
        try:
            check = api.parse_scaffold(
                "MOVE_CHECK",
                VALIDATOR_SYSTEM,
                (
                    f"=== CHARACTER SHEET AND RULES ===\n{self.agent.agg_context()}\n\n"
                    f"=== PROPOSED MOVE BY {title} ===\n{proposed}\n\n"
                    "Does the proposed move contradict the character sheet or the game rules?"
                ),
                MoveCheck,
            )
        except Exception as e:
            log("MOVE_CHECK", f"{title}: check failed open: {type(e).__name__}: {e}")
            check = MoveCheck(valid=True, objection="")

        if not check.valid:
            # One bounce, then the analyst's second answer stands.
            log("VALIDATOR", f"{title}: move objected: {check.objection}")
            action = api.parse_scaffold(
                "ANALYST_ACTION",
                system,
                user
                + f"\n\nA move checker raised this objection to the previously proposed move: {check.objection}\n"
                "Propose the move again, addressing the objection.",
                make_action_model(self.agent),
            )
        return action

    # -- decision sheet -------------------------------------------------------

    def decide(self, api, state, base_model_class):
        self.refresh_plan(api)
        title = self.agent.character.title
        metric = METRICS[title][0]
        model_class = with_resource_posture(base_model_class)
        system = ANALYST_SYSTEM.format(title=title, metric=metric)
        user = self._situation(state) + "\n\nFill out the character's complete decision sheet."
        return api.parse_scaffold("ANALYST_DECISION", system, user, model_class)


def make_scaffolds(agents) -> dict:
    """Empty dict on the vanilla arm; one Scaffold per scaffolded title on
    the structure arm. Arm is read from HAMPTON_ARM at setup time."""
    if current_arm() != "structure":
        return {}
    return {
        agent.character.title: Scaffold(agent)
        for agent in agents
        if agent.character.title in SCAFFOLDED_TITLES
    }
