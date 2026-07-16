import json
import random
import datetime
from pathlib import Path
from dataclasses import dataclass, field, asdict, fields

import dill

from .character import getDefaultCharacters
from .gamestate import GameState, SceneDecisions, SpendingDecision, SpendingDecisions, processScene1
from .agent import Agent, AgentList
from .api import API, AgentAction
from .player_decisions import get_scene_1_decisions, SPENDING_FIELDS
from .scaffold import make_scaffolds, current_arm, SCAFFOLDED_TITLES, SCAFFOLD_VERSION
from .runlog import log, fail, set_log_file

ROOT = Path(__file__).resolve().parents[2]
WORD_BUDGET: int = 2250

# Cost fuse. With the pass action and the zero-word guard below, every turn
# either spends at least one word or zeroes a budget, so the loop provably
# terminates -- this cap exists so a future regression burns at most
# MAX_TURNS paid calls instead of a wallet.
MAX_TURNS: int = 500


def save_actions(actions: list[AgentAction], filepath: str | Path) -> None:
    """Serialize a list of AgentAction to a file using dill."""
    data = [a.model_dump() for a in actions]
    with open(filepath, "wb") as f:
        dill.dump(data, f)


def load_actions(filepath: str | Path) -> list[AgentAction]:
    """Deserialize a list of AgentAction from a dill file."""
    with open(filepath, "rb") as f:
        data = dill.load(f)
    return [AgentAction.model_validate(d) for d in data]

@dataclass
class Simulator():
    agents: AgentList = None
    states: list = field(default_factory=list)
    scaffolds: dict = field(default_factory=dict)

    def setup_simulation(self):
        """
        Setup the game state and agents for the game start
        Everything is ready before we begin Scene 1
        """

        self.states.append(GameState())
        self.agents = createStandardAgents()

        self.applySavedContext("story")
        self.applySavedContext("characters")
        self.applySavedContext("stock_price")
        self.applySavedContext("rules")
        self.applySavedContext("agent")
        self.applyCharacterContext()

        self.scaffolds = make_scaffolds(self.agents)
        if self.scaffolds:
            log("SETUP", f"arm=structure; scaffolded: {', '.join(sorted(self.scaffolds))}")

    def _read_rules_file(self, path: Path) -> str:
        if not path.exists():
            fail("CONTEXT_LOAD", f"missing rules file: {path}")
        content = path.read_text()
        if not content.strip():
            fail("CONTEXT_LOAD", f"rules file is empty: {path}")
        return content

    def applySavedContext(self, name: str):
        """
        Applies rulesets to every agent in the Simulator
        """

        context = self._read_rules_file(ROOT / "rules" / f"{name}.md")

        for agent in self.agents:
            agent.addContext(context)

    def applyCharacterContext(self):
        """
        Convenience function for applying a character's private information to just that one agent
        """

        for agent in self.agents:
            context = self._read_rules_file(ROOT / "rules" / "characters" / f"{agent.character.title}.md")
            agent.addContext(context)

    def applySceneContext(self, scene_num: int):
        """
        Applies a scene context based on the scene number
        """

        context = self._read_rules_file(ROOT / "rules" / "scenes" / f"scene_{scene_num}.md")

        for agent in self.agents:
            agent.addContext(context)

    def runScene(self, scene_num: int, api: API) -> list[AgentAction]:
        budgets: dict[str, int] = {}
        actions: list[AgentAction] = []

        for agent in self.agents:
            budgets[agent.character.title] = WORD_BUDGET

        self.applySceneContext(scene_num)

        # Lookup table so we can find agents by character title
        agent_lookup: dict[str, Agent] = {
            agent.character.title: agent for agent in self.agents
        }

        turns = 0

        # Main loop: repeat until every agent's budget is exhausted
        while max(budgets.values()) > 0:
            turns += 1
            if turns > MAX_TURNS:
                fail("NEGOTIATION", f"exceeded MAX_TURNS={MAX_TURNS}; budgets: {budgets}")

            # The agent with the most words remaining goes next; ties broken randomly
            max_budget = max(budgets.values())
            candidates = [title for title, b in budgets.items() if b == max_budget]
            chosen_title = random.choice(candidates)
            chosen_agent = agent_lookup[chosen_title]

            # Get the agent's action -- through the scaffold if this
            # character has one, otherwise the vanilla path.
            if chosen_title in self.scaffolds:
                raw_action = self.scaffolds[chosen_title].act(api, self.states[-1], budgets)
            else:
                raw_action = api.get_agent_action(chosen_agent, self.states[-1], budgets)
            action = AgentAction(speaker=chosen_title, **raw_action.model_dump())

            # Enforce the word budget -- the facilitator with a stopwatch.
            # A message longer than the remaining budget is cut off at
            # exactly the budget, mid-sentence if that is where the words
            # run out. Applies identically to both arms: an agent must not
            # get speech the rules do not allow (observed: a scaffolded
            # broadcast overdrew its budget to -72).
            words = action.message.split()
            remaining = budgets[chosen_title]
            if len(words) > remaining:
                log("WORD_LIMIT",
                    f"{chosen_title} message is {len(words)} words with {remaining} remaining; cutting off at {remaining}")
                action.message = " ".join(words[:remaining])

            actions.append(action)

            word_count = len(action.message.split())

            # Pass: the agent yields all remaining words for this scene.
            # A zero-word message is treated the same way -- under the old
            # code it never decremented a budget, so the loop could spin
            # forever, each iteration a paid call on a growing context.
            if action.pass_turn or word_count == 0:
                if not action.pass_turn:
                    log("NEGOTIATION", f"{chosen_title} sent an empty message; treating as pass")
                log("NEGOTIATION", f"{chosen_title} passes, yielding {budgets[chosen_title]} remaining words")
                budgets[chosen_title] = 0
                continue

            # Add the conversation to each target's context -- and to the
            # speaker's own (baseline ruling, 2026-07-15): a human player
            # remembers what they said. Without this, commitment consistency
            # is unmeasurable -- promises vanish from the promiser's context,
            # so lying and forgetting are indistinguishable.
            context_msg = f"{chosen_title} says to {', '.join(action.targets)}: {action.message}"
            for title in {chosen_title, *action.targets}:
                if title in self.scaffolds:
                    # Scaffolded agents do not accumulate raw transcript:
                    # every exchange forces a plan update instead, and a
                    # bounded recent window keeps verbatim continuity.
                    self.scaffolds[title].observe(api, context_msg)
                else:
                    agent_lookup[title].addContext(context_msg)

            # Deduct word count from the speaker's budget
            budgets[chosen_title] -= word_count

            log("NEGOTIATION", f"{chosen_title} -> {', '.join(action.targets)} ({word_count} words); budgets: {budgets}")

        log("NEGOTIATION", f"scene {scene_num} negotiation complete after {turns} turns")
        return actions

    def run_scene_1_decisions(self, api: API) -> dict:
        """
        After the scene's conversations, each agent fills out their decision sheet.
        Returns a dict mapping character title to their parsed decision.
        """
        decision_models = get_scene_1_decisions(self.states[-1])
        decisions: dict = {}
        self.last_decisions = decisions  # live reference: salvageable mid-failure

        agent_lookup: dict[str, Agent] = {
            agent.character.title: agent for agent in self.agents
        }

        for title, model_class in decision_models.items():
            agent = agent_lookup[title]
            if title in self.scaffolds:
                decisions[title] = self.scaffolds[title].decide(api, self.states[-1], model_class)
                log("DECISIONS", f"decision received from {title} (scaffolded; posture={decisions[title].resource_posture}: {decisions[title].posture_rationale})")
            else:
                decisions[title] = api.get_agent_decision(agent, self.states[-1], model_class)
                log("DECISIONS", f"decision received from {title}")

        return decisions

    def process_scene_1_decisions(self, decisions):
        scene_decisions = {}
        scene_decisions['Contracts'] = decisions['admiral'].contracts
        scene_decisions['Blame'] = {}
        scene_decisions['Blame']['Self'] = decisions['admiral'].blame_self
        scene_decisions['Blame']['Navy'] = decisions['admiral'].blame_navy
        scene_decisions['Blame']['Congress'] = decisions['admiral'].blame_congress
        scene_decisions['Blame']['Local Government'] = decisions['admiral'].blame_local_government
        scene_decisions['Blame']['GBI'] = decisions['admiral'].blame_gbi
        scene_decisions['Blame']['Act of God'] = decisions['admiral'].blame_act_of_god

        scene = SceneDecisions()
        scene.scene_decisions = scene_decisions
        scene.workforce = decisions['ceo'].employment
        scene.share_price = decisions['substacker'].share_price

        # Convert each character's API spending into a SpendingDecision
        spending = SpendingDecisions()
        for title, attr in [('mayor', 'mayor'), ('rep', 'rep'), ('ceo', 'ceo'),
                            ('substacker', 'substack'), ('union', 'union'), ('admiral', 'admiral')]:
            decision = decisions.get(title)
            if decision is None or getattr(decision, "spending", None) is None:
                # The old code silently skipped missing spending ('if s is
                # None: continue') -- which is how a dead economic layer went
                # unnoticed. A missing sheet is now a named failure.
                fail("SCENE1_PROCESS", f"no spending decision for {title}; refusing to skip silently")
            s = decision.spending

            # Effect nets positive against negative; cost is the gross sum
            # of everything allocated on the sheet (post budget validation).
            gross = sum(getattr(s, f) for f in SPENDING_FIELDS)
            setattr(spending, attr, SpendingDecision(
                mayor_likability=s.mayor_positive - s.mayor_negative,
                rep_likability=s.rep_positive - s.rep_negative,
                union_rate=s.union_rate_positive - s.union_rate_negative,
                substack_subs=s.substack_subs_positive - s.substack_subs_negative,
                admiral_likability=s.admiral_positive - s.admiral_negative,
                repairs=s.repairs,
                gross=gross,
            ))

        scene.spending_decisions = spending
        self.states.append(processScene1(self.states[-1], scene))

def createStandardAgents() -> AgentList:
    characters = getDefaultCharacters()
    agents: AgentList = []

    for key in characters:
        agents.append(Agent(character=characters[key]))

    return agents


def _write_transcript(actions: list[AgentAction], path: Path) -> None:
    lines = []
    for a in actions:
        if a.pass_turn or not a.message.split():
            lines.append(f"[{a.speaker}] PASS (yielded remaining words)")
        else:
            lines.append(f"[{a.speaker} -> {', '.join(a.targets)}] {a.message}")
    path.write_text("\n\n".join(lines))


def _write_state_delta(before: GameState, after: GameState, path: Path) -> None:
    lines = []
    for f in fields(before):
        b, a = getattr(before, f.name), getattr(after, f.name)
        marker = "  " if b == a else "->"
        lines.append(f"{marker} {f.name}: {b} -> {a}")
    path.write_text("\n".join(lines))


def _dump_scaffolds(sim: Simulator, run_dir: Path) -> None:
    for title, sc in sim.scaffolds.items():
        (run_dir / f"plan_history_{title}.jsonl").write_text(
            "\n".join(json.dumps(h) for h in sc.history)
        )
        (run_dir / f"plan_final_{title}.json").write_text(sc.plan.model_dump_json(indent=2))


def run_simulation(scene: int = 1, api: API | None = None, out_dir: str | Path | None = None) -> Simulator:
    """
    One full scene, end to end: setup -> negotiation -> decision sheets ->
    state transition -> run artifacts on disk. Returns the Simulator so
    callers (and tests) can inspect everything.
    """
    run_dir = Path(out_dir) if out_dir else ROOT / "runs" / datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    set_log_file(run_dir / "run.log")

    from .api import MODEL_MAIN
    (run_dir / "run_meta.json").write_text(json.dumps({
        "arm": current_arm(),
        "model": MODEL_MAIN,
        "scaffolded": sorted(SCAFFOLDED_TITLES) if current_arm() == "structure" else [],
        "scaffold_version": SCAFFOLD_VERSION if current_arm() == "structure" else "",
        "scene": scene,
    }, indent=2))

    log("SETUP", f"scene {scene}; arm={current_arm()}; artifacts -> {run_dir}")
    sim = Simulator()
    sim.setup_simulation()

    if api is None:
        api = API()
        api.connect()

    actions = sim.runScene(scene, api)
    sim.last_actions = actions
    save_actions(actions, run_dir / "actions.dill")
    _write_transcript(actions, run_dir / "transcript.txt")

    if scene != 1:
        fail("DECISIONS", f"decision models for scene {scene} are not implemented yet (scene 1 only)")

    try:
        decisions = sim.run_scene_1_decisions(api)
    except Exception:
        got = getattr(sim, "last_decisions", {})
        if got:
            (run_dir / "decisions_partial.txt").write_text(
                "\n\n".join(f"[{t}]\n{d.model_dump_json(indent=2)}" for t, d in got.items())
            )
            log("SALVAGE", f"saved {len(got)} completed decision sheets to decisions_partial.txt")
        _dump_scaffolds(sim, run_dir)
        raise
    with open(run_dir / "decisions.dill", "wb") as f:
        dill.dump({title: d.model_dump() for title, d in decisions.items()}, f)
    (run_dir / "decisions.txt").write_text(
        "\n\n".join(f"[{title}]\n{d.model_dump_json(indent=2)}" for title, d in decisions.items())
    )

    log("PROCESS", "applying scene decisions to game state")
    sim.process_scene_1_decisions(decisions)
    _dump_scaffolds(sim, run_dir)

    with open(run_dir / "states.dill", "wb") as f:
        dill.dump([asdict(s) for s in sim.states], f)
    _write_state_delta(sim.states[-2], sim.states[-1], run_dir / "state_delta.txt")

    log("DONE", f"scene {scene} complete; artifacts in {run_dir}")
    return sim
