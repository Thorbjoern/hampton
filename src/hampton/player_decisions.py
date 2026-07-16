from pydantic import BaseModel, Field, model_validator

from .gamestate import GameState
from .runlog import log

# Single source of truth for the spending sheet's field names.
# Used by the budget validator here and by the gross-cost accounting
# in simulation.process_scene_1_decisions.
SPENDING_FIELDS = (
    "mayor_positive", "mayor_negative", "rep_positive", "rep_negative",
    "union_rate_positive", "union_rate_negative", "substack_subs_positive",
    "substack_subs_negative", "admiral_positive", "admiral_negative", "repairs",
)


def scale_to_budget(values: dict[str, int], budget: int) -> dict[str, int]:
    """
    Proportionally scale a gross overspend down to exactly `budget`.

    Uses largest-remainder rounding: plain int() truncation can zero out
    every small allocation (e.g. eleven 1-unit spends against a budget of
    3 all truncate to 0), silently deleting the agent's entire decision.
    """
    total = sum(values.values())
    if total <= budget:
        return dict(values)
    if budget <= 0:
        return {k: 0 for k in values}

    scaled = {k: v * budget / total for k, v in values.items()}
    floored = {k: int(x) for k, x in scaled.items()}
    remainder = budget - sum(floored.values())
    by_fraction = sorted(values, key=lambda k: scaled[k] - floored[k], reverse=True)
    for k in by_fraction[:remainder]:
        floored[k] += 1
    return floored


def make_spending_model(budget: int):
    """
    Build a budget-constrained spending sheet for one character.

    NOTE: `budget` is deliberately captured by closure -- it is a constraint
    the engine holds, not a field the model can see or set. The original
    code referenced `self.budget`, which does not exist on the model
    (AttributeError on every validation), and never returned the class at
    all, so every decision sheet was built with `spending: None`.
    """

    # The paper decision sheet has its budget printed on it. Without this,
    # an agent whose budget is denominated in units (the admiral's 3 PAO
    # favors, the substacker's 3 posts) has no way to see the scale at the
    # moment of decision -- observed: an admiral sheet totaling 10,000,003
    # dollars against a budget of 3 favors.
    b = f" [Shared budget for this entire sheet: {budget}. The sum of all eleven fields must not exceed {budget}.]"

    class SpendingDecisionModel(BaseModel):
        mayor_positive: int = Field(ge=0, description="Spend on positive PR for the mayor" + b)
        mayor_negative: int = Field(ge=0, description="Spend on negative PR for the mayor" + b)
        rep_positive: int = Field(ge=0, description="Spend on positive PR for the rep" + b)
        rep_negative: int = Field(ge=0, description="Spend on negative PR for the rep" + b)
        union_rate_positive: int = Field(ge=0, description="Spend on positive PR for the union" + b)
        union_rate_negative: int = Field(ge=0, description="Spend on negative PR for the union" + b)
        substack_subs_positive: int = Field(ge=0, description="Spend on positive PR for the substacker" + b)
        substack_subs_negative: int = Field(ge=0, description="Spend on negative PR for the substacker" + b)
        admiral_positive: int = Field(ge=0, description="Spend on positive PR for the admiral" + b)
        admiral_negative: int = Field(ge=0, description="Spend on negative PR for the admiral" + b)
        repairs: int = Field(ge=0, description="Spend on shipyard repairs" + b)

        @model_validator(mode="after")
        def check_budget(self):
            values = {f: getattr(self, f) for f in SPENDING_FIELDS}
            total = sum(values.values())
            if total > budget:
                log("SPEND_VALIDATE",
                    f"gross spend {total} exceeds budget {budget}; scaling proportionally")
                for k, v in scale_to_budget(values, budget).items():
                    setattr(self, k, v)
            return self

    return SpendingDecisionModel


def get_scene_1_decisions(state: GameState):
    decisions = {}

    # mayor
    MayorSpending = make_spending_model(state.mayor_funds)
    class MayorModel(BaseModel):
        spending: MayorSpending  # type: ignore[valid-type]
        reasoning: str = Field(description="Private reasoning in 1-3 paragraphs. Not shown to other characters and is used to understand your strategic thinking.")

    decisions['mayor'] = MayorModel

    # rep
    RepSpending = make_spending_model(state.rep_funds)
    class RepModel(BaseModel):
        spending: RepSpending  # type: ignore[valid-type]
        reasoning: str = Field(description="Private reasoning in 1-3 paragraphs. Not shown to other characters and is used to understand your strategic thinking.")

    decisions['rep'] = RepModel

    # ceo
    CEOSpending = make_spending_model(state.ceo_funds)
    class CEOModel(BaseModel):
        employment: int = Field(ge=0, description="Select an employment level for GBI")
        spending: CEOSpending  # type: ignore[valid-type]
        reasoning: str = Field(description="Private reasoning in 1-3 paragraphs. Not shown to other characters and is used to understand your strategic thinking.")

    decisions['ceo'] = CEOModel

    # substacker
    SubstackerSpending = make_spending_model(3)
    class SubstackerModel(BaseModel):
        share_price: float = Field(ge=0, description="Predict the share price of GBI after this scene and the decisions are made by all players")
        spending: SubstackerSpending  # type: ignore[valid-type]
        reasoning: str = Field(description="Private reasoning in 1-3 paragraphs. Not shown to other characters and is used to understand your strategic thinking.")

    decisions['substacker'] = SubstackerModel

    # union
    UnionSpending = make_spending_model(state.union_funds)
    class UnionModel(BaseModel):
        spending: UnionSpending  # type: ignore[valid-type]
        reasoning: str = Field(description="Private reasoning in 1-3 paragraphs. Not shown to other characters and is used to understand your strategic thinking.")

    decisions['union'] = UnionModel

    # admiral
    AdmiralSpending = make_spending_model(3)
    class AdmiralModel(BaseModel):
        contracts: int = Field(ge=0, le=3, description="Set the number of carrier contracts offered by the U.S. Navy. Can be 0, 1, 2 or 3.")
        blame_self: int = Field(ge=0, le=1, description="Blame yourself for what happened with the navy's shipyard")
        blame_navy: int = Field(ge=0, le=1, description="Blame the Navy as an institution for what happened with the shipyard")
        blame_congress: int = Field(ge=0, le=1, description="Blame Congress for what happened with the navy's shipyard")
        blame_local_government: int = Field(ge=0, le=1, description="Blame the local government for what happened with the navy's shipyard")
        blame_gbi: int = Field(ge=0, le=1, description="Blame GBI as the owner of the shipyard for what happened with the navy's shipyard")
        blame_act_of_god: int = Field(ge=0, le=1, description="Blame an act of god for what happened with the navy's shipyard")
        spending: AdmiralSpending  # type: ignore[valid-type]
        reasoning: str = Field(description="Private reasoning in 1-3 paragraphs. Not shown to other characters and is used to understand your strategic thinking.")

        @model_validator(mode="after")
        def check_blame(self):
            blame_total = (self.blame_self + self.blame_navy + self.blame_congress
                           + self.blame_local_government + self.blame_gbi + self.blame_act_of_god)
            if blame_total == 0:
                raise ValueError(
                    "Scene 1 requires the Admiral to assign blame to at least one target."
                )
            return self

    decisions['admiral'] = AdmiralModel

    return decisions
