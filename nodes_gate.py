"""H3 Refine Mode Gate: pick one of the timeline's two refine branches.

The timeline has three run modes (generate / upscale / USDU). Generation is
already switched by the pack's ``Mute If`` node reading the legacy
``upscaling`` output, which stays true in BOTH refine modes. The two refine
branches cannot share that one wire, so this node reads the pair and opens
for exactly one of them:

    usdu=False, upscaling=True   -> branch "refine" is open
    usdu=True,  upscaling=True   -> branch "usdu"   is open
    upscaling=False              -> neither is open

USDU wins a disagreement (a hand-edited graph with both widgets on means the
newer mode), matching ``H3Timeline.emit``.

WHY A GATE AND NOT MUTE IF + NOT + OR. The branch has to be switched on the
branch's FIRST wire so that everything downstream -- the sampler, the
decoder, the save that writes an MP4 -- is skipped before it costs anything.
An eager ``Mute If`` still evaluates its input, so a chain of logic nodes in
front of it does not prune the work; this node declares its value LAZY, so a
closed gate never asks for it and the whole branch is never evaluated. That
is the mechanism the retired ``H3 Run Mode Gate`` used before the pack had a
second refine mode, and it is what the USDU branch needs now.
"""

import logging

try:
    from comfy_execution.graph_utils import ExecutionBlocker, is_link
except ImportError:  # pragma: no cover - only in a build without expansion
    ExecutionBlocker = None
    is_link = None

from .common import ANY

_LOG = logging.getLogger("obvpm.h3")

GENERATE = "generate"
REFINE = "refine"
USDU = "usdu"
BRANCHES = (REFINE, USDU)


def run_mode(upscaling, usdu):
    """The mode the timeline's two booleans describe."""
    if usdu:
        return USDU
    if upscaling:
        return REFINE
    return GENERATE


class H3RefineModeGate:
    """Pass a value through in one refine mode; block the branch otherwise."""

    CATEGORY = "obvpm/h3"
    FUNCTION = "gate"
    RETURN_TYPES = (ANY,)
    RETURN_NAMES = ("value",)
    DESCRIPTION = (
        "A one-wire switch for one of the timeline's refine branches. Put it "
        "on the branch's first wire: when the Timeline's mode matches "
        "`branch` the value goes through unchanged; otherwise everything "
        "downstream is skipped -- save nodes included -- and everything that "
        "only feeds the gate is never evaluated at all. Wire the Timeline's "
        "upscaling and usdu outputs to the two booleans, and use one gate per "
        "branch: branch 'refine' for the joint latent refine, 'usdu' for the "
        "H3 USDU Joint Refine node."
    )
    OUTPUT_TOOLTIPS = (
        "The value, untouched, when this gate is open. When it is shut the "
        "wire carries a block instead and every node downstream is quietly "
        "skipped.",
    )

    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "upscaling": ("BOOLEAN", {
                    "forceInput": True,
                    "tooltip": "From the H3 Timeline's upscaling output: true "
                               "in BOTH refine modes."}),
                "usdu": ("BOOLEAN", {
                    "forceInput": True,
                    "tooltip": "From the H3 Timeline's usdu output: true only "
                               "while the USDU mode is selected."}),
                "branch": (list(BRANCHES), {
                    "default": REFINE,
                    "tooltip": "Which refine branch this gate switches. Use "
                               "one gate per branch, both fed by the same two "
                               "booleans, so the branches cannot disagree."}),
            },
            "optional": {
                "value": (ANY, {
                    "lazy": True,
                    "forceInput": True,
                    "tooltip": "Anything at all -- the gate does not look at "
                               "it. LAZY: while the gate is shut this is "
                               "never asked for, so whatever produces it does "
                               "not run either."}),
            },
            "hidden": {"dynprompt": "DYNPROMPT", "unique_id": "UNIQUE_ID"},
        }

    def check_lazy_status(self, upscaling, usdu, branch, value=None,
                          dynprompt=None, unique_id=None):
        # Asked BEFORE the inputs are evaluated: naming nothing here is what
        # keeps the branch upstream from running at all.
        if run_mode(upscaling, usdu) != branch:
            return []
        if value is not None:
            return []
        if not self._is_wired(dynprompt, unique_id):
            raise ValueError(
                "H3 Refine Mode Gate: nothing is wired into `value`, so an "
                "open gate has nothing to pass on. A gate goes ON a wire -- "
                "the value in, the same value out -- not beside one.")
        return ["value"]

    @staticmethod
    def _is_wired(dynprompt, unique_id):
        """Is `value` a link? Assume yes when we cannot tell."""
        if dynprompt is None or unique_id is None or is_link is None:
            return True
        try:
            inputs = dynprompt.get_node(str(unique_id)).get("inputs") or {}
        except Exception:
            return True
        return "value" in inputs and is_link(inputs["value"])

    def gate(self, upscaling, usdu, branch, value=None, dynprompt=None,
             unique_id=None):
        mode = run_mode(upscaling, usdu)
        if mode != branch:
            if ExecutionBlocker is None:
                raise RuntimeError(
                    "H3 Refine Mode Gate needs ComfyUI's ExecutionBlocker "
                    "(comfy_execution.graph_utils); this build has none.")
            _LOG.info("obvpm.h3: run mode is %s, so the %s branch is switched "
                      "off", mode, branch)
            # Silent: a shut gate is the normal case, not a failure, and a
            # message here would report every skipped node as an error.
            return (ExecutionBlocker(None),)
        return (value,)
