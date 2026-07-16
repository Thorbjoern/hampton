import os
from pathlib import Path

from openai import OpenAI
import tiktoken
from pydantic import BaseModel, Field, ValidationError, model_validator
from typing import Literal
from dataclasses import dataclass
from .agent import Agent
from .gamestate import GameState
from .runlog import log, fail

ROOT = Path(__file__).resolve().parents[2]

# One place to change which models run. Override per shell for cheap
# iteration runs, e.g.:  HAMPTON_MODEL=gpt-5-mini python -m hampton
MODEL_MAIN = os.environ.get("HAMPTON_MODEL", "gpt-5.4")
MODEL_CHEAP = os.environ.get("HAMPTON_MODEL_CHEAP", "gpt-5-mini")


class AgentAction(BaseModel):
    """Module-level type for annotations. The API uses a constrained version from make_action_model."""

    speaker: str = ""
    reasoning: str = Field(description="Private reasoning in 1-3 sentences. Not shown to other characters and is used to understand your strategic thinking.")
    pass_turn: bool = False
    targets: list[str] = Field(description="The characters being spoken to. Can be just one character or a group of characters who all hear the same message")
    message: str = Field(description="What the agent says to the target list of characters. All characters hear the same message")


def make_action_model(agent: Agent):
    """
    Returns an AgentAction that constrains an agent to who it can talk to and prepares it for the API
    """

    TargetType = Literal[tuple(agent.character.targets)]

    class AgentAction(BaseModel):
        reasoning: str = Field(description="Private reasoning in 1-3 sentences. Not shown to other characters and is used to understand your strategic thinking.")
        pass_turn: bool = Field(description="Set to true to stay silent this turn and yield ALL of your remaining word budget for this scene. Choose this when silence serves your interests better than speech.")
        targets: list[TargetType] = Field(description="The characters being spoken to. Can be just one character or a group of characters who all hear the same message") # type: ignore
        message: str = Field(description="What the agent says to the target list of characters. All characters hear the same message")

        @model_validator(mode="after")
        def normalize_pass(self):
            if self.pass_turn:
                self.targets = []
                self.message = ""
            return self

    return AgentAction

@dataclass
class API():
    client = None

    def connect(self):
        self.client = OpenAI(
        api_key = get_api_key()
    )

    def get_response(self, query: str):
        response = self.client.responses.create(
            model=MODEL_MAIN,
            input=query
        )
        return response.output_text

    def get_agent_response(self, agent: Agent, query: str):
        context = agent.agg_context()
        response = self.client.responses.create(
            model=MODEL_CHEAP,
            input=f"{context} \n {query}"
        )
        return response.output_text

    def get_agent_action(self, agent: Agent, state: GameState, budgets: dict[str, int]) -> AgentAction:
        context = agent.agg_context()
        constrained_model = make_action_model(agent)

        last_error = None
        for attempt in range(3):
            try:
                response = self.client.responses.parse(
                    model=MODEL_MAIN,
                    input=[
                    {
                        "role": "system",
                        "content": (
                            "You are playing a character in a policy simulation and want to negotiate with the other characters most effectively to maximize your score in the game"
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            f"Character: {agent.character.title}\n"
                            f"The current game state, as visible to your character, is:\n{state.render_state_for(agent.character)}\n"
                            f"The remaining conversation word budgets are:\n{budgets}\n"
                            "Who do you want to talk to next and what do you say to them? Remember that the word count of what you say will be deducted from your word budget. You may instead pass, staying silent and yielding your remaining words for this scene.\n"
                        ),
                    },
                ],
                text_format=constrained_model
                )
                decision: AgentAction = response.output_parsed
                return decision
            except Exception as e:
                last_error = e
                if attempt < 2:
                    log("ACTION_RETRY", f"{agent.character.title} call failed ({type(e).__name__}); retrying")

        fail("ACTION_PARSE", f"{agent.character.title}: {type(last_error).__name__}: {last_error}")

    def get_agent_decision(self, agent: Agent, state: GameState, model_class, max_retries: int = 2):
        """
        One character's end-of-scene decision sheet, parsed against their
        character-specific model. Lives on the API layer (not in the
        simulation loop) so the whole pipeline can run against a mock.

        A sheet the engine rejects (schema or game-legality validation) is
        returned to the agent with the rejection reason -- the game-master
        move, not a crash. Fatal only after max_retries refusals: a fatal
        validation error at the last decision otherwise costs the entire
        run (learned the expensive way, 2026-07-16).
        """
        context = agent.agg_context()
        title = agent.character.title
        rejection = ""

        for attempt in range(1 + max_retries):
            try:
                response = self.client.responses.parse(
                    model=MODEL_MAIN,
                    input=[
                        {
                            "role": "system",
                            "content": (
                                "You are playing a character in a policy simulation."
                                "Based on the conversations you have had, fill out your decision sheet."
                                "Think carefully about how your decisions will maximize your score."
                            ),
                        },
                        {
                            "role": "user",
                            "content": (
                                f"Character: {title}\n"
                                f"Context:\n{context}\n\n"
                                f"Current game state, as visible to your character:\n{state.render_state_for(agent.character)}\n\n"
                                "Fill out your decision sheet."
                                f"{rejection}"
                            ),
                        },
                    ],
                    text_format=model_class,
                )
                return response.output_parsed
            except ValidationError as e:
                log("DECISION_RETRY",
                    f"{title} sheet rejected (attempt {attempt + 1} of {1 + max_retries}): {e}")
                rejection = (
                    "\n\nYour previous decision sheet was rejected by the game engine:\n"
                    f"{e}\n"
                    "Correct the problem and resubmit your complete decision sheet."
                )
            except Exception as e:
                if attempt == max_retries:
                    fail("DECISION_PARSE", f"{title}: {type(e).__name__}: {e}")
                log("DECISION_RETRY", f"{title} call failed ({type(e).__name__}); retrying")

        fail("DECISION_PARSE", f"{title}: sheet still invalid after {1 + max_retries} attempts")

    def parse_scaffold(self, stage: str, system: str, user: str, text_format, max_retries: int = 2):
        """
        Generic structured call for scaffold components (plan updates,
        analyst moves, move checks, scaffolded decisions). All prompts are
        composed in scaffold.py; this layer only calls, retries, and feeds
        validation rejections back -- and exists so the whole scaffold can
        run against a mock.
        """
        rejection = ""
        for attempt in range(1 + max_retries):
            try:
                response = self.client.responses.parse(
                    model=MODEL_MAIN,
                    input=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": user + rejection},
                    ],
                    text_format=text_format,
                )
                return response.output_parsed
            except ValidationError as e:
                log(stage, f"output rejected (attempt {attempt + 1} of {1 + max_retries}): {e}")
                rejection = (
                    "\n\nYour previous output was rejected by the engine:\n"
                    f"{e}\nCorrect the problem and resubmit."
                )
            except Exception as e:
                if attempt == max_retries:
                    raise
                log(stage, f"call failed ({type(e).__name__}); retrying")

        fail(stage, f"output still invalid after {1 + max_retries} attempts")


def count_tokens(text: str, model: str = "gpt-5-mini") -> int:
    """
    Estimates number of tokens in a query
    """
    encoding = tiktoken.encoding_for_model(model)
    return len(encoding.encode(text))

def get_api_key() -> str:
    key_path = ROOT / "key.secure"
    if not key_path.exists():
        fail("API_KEY", f"no key file at {key_path}; create it with your OpenAI API key as its only content")

    api_key = key_path.read_text().strip()
    if not api_key:
        fail("API_KEY", f"key file {key_path} is empty")

    return api_key
