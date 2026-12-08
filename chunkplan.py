"""Odd-first chunk planning: roots are the odd chunks, bridges fill gaps.

Why this exists: every masked extend re-samples its parent's tail window
in a fresh pass, so a chain of extends accumulates sampling/VAE drift --
each generation looks a little flatter and sharper than the last. The
plan removes chains entirely. The odd chunks (1, 3, 5, ...) are
independent first-pass ROOT generations; the even chunks (2, 4, ...) each
bridge one gap in exactly ONE pass, pinned at the head by the left
neighbour's tail (masked extend) and at the tail by the right neighbour's
head (both-mode arrival). Every delivered frame is therefore sampled
exactly once, no matter how long the soundtrack is, and every join is a
measured-seamless bridge rather than a chain link.

One exception keeps the end of a soundtrack honest. When the audio ends
inside the LAST bridge's window -- the head frames that bridge already
borrows from the final root -- the final root would start at or after the
audio end: it would generate a chunk of silence, and the speaker would
mouth nothing or talk gibberish. The plan therefore omits that root and
closes on the even chunk instead: the last bridge becomes a single-pin
CLOSING EXTEND (a masked extend of the last root's tail, no right
neighbour), and its length is cut to just cover the remaining audio.
The schedule then has an even number of runs and ends on an even chunk.
When the audio really does end inside the final root (needed > window)
nothing changes: that root is still needed, and the existing short-root
rule applies.

Geometry (all raw frames on the 24 fps grid; W, C and L live on the
shared AV grid so masked runs and their audio ticks stay legal):

    W  bridge window, pinned on BOTH sides of every bridge
    C  odd chunk length (also the bridge length L, so stride is symmetric)
    S = C + L - 2W      odd-to-odd stride (2*(C-W) when L == C)

    root   j (0-based): raw_start = base + j*S,           frames = C
    bridge j (roots j, j+1): raw_start = base + j*S+C-W,  frames = L
    closing extend (last root only): raw_start = last_root+C-W,
                                     frames = closing_extend_frames(...)

A bridge's before-pin takes the left root's last W raw frames (its
source_start is C-W), and its after-pin takes the right root's first W
raw frames (source_start 0); both anchors agree exactly when the right
root sits S frames after the left one -- which is what the slots encode.
The closing extend has only the before-pin: its head W frames are the
last root's tail, and the frames past them are the new delivered sound.

Coverage: (n_roots - 1)*S + last_root_frames >= audio frames, and a
closing plan's coverage is the extend's raw end. The LAST root, though,
is cut to the audio it actually has to cover instead of a full chunk:
needed = audio - (n_roots-1)*S frames (its first W frames are the
bridge's motion context, already inside that count). When needed is
still more than W, the root is real: plus one second of headroom, floored
at 5 s and capped at C -- under 5 s of audio left generate 5 s, 5-9 s
generate needed+1, 9 s and up generate the normal chunk. When needed is
W or less, the plan closes on the bridge instead (see above) and there is
no final root at all.

Generation ORDER interleaves the two roles: root 1, root 2, bridge 2,
then root 3, bridge 4, root 4, bridge 6, ... -- each bridge runs as soon
as its two roots exist, so the timeline closes each gap right after
opening it instead of leaving every hole until the end. The closing
extend runs last, right after the root it extends (it has no right
neighbour to wait for). A bridge can never be scheduled before its roots.
A slot counts as filled when a clip on the timeline carries a saved audio
anchor at exactly its raw_start -- the same anchors Apply Pins writes into
every take's sidecar, so "what is done" is read from the timeline itself
and the plan survives reloads, reorders and partial sessions.
"""
import logging
import math

from . import frames as fr

_LOG = logging.getLogger("obvpm.h3")

# Bridge windows that are legal masked windows AND offered in the UI.
WINDOW_CHOICES = ("39", "90")


def audio_frames(track):
    """Frames of soundtrack to cover: the row's duration, else the file."""
    if track["duration"] > 0:
        return int(round(track["duration"] * fr.FPS))
    from .timeline_audio import audio_path
    import av
    seconds = 0.0
    with av.open(audio_path(track["file"])) as container:
        if container.duration:
            seconds = container.duration / 1_000_000.0
        else:
            for stream in container.streams.audio:
                if stream.duration and stream.time_base:
                    seconds = float(stream.duration * stream.time_base)
                break
    if not seconds > 0 or not math.isfinite(seconds):
        raise ValueError("chunk plan: cannot read the duration of %s; set "
                         "the audio row's duration s instead." % track["file"])
    return int(round(seconds * fr.FPS))


def last_root_frames(needed, C, window):
    """Length of the FINAL root, when one is still needed.

    ``needed`` is the audio from the last root's slot to the end of the
    soundtrack -- the root's first W frames are the bridge's motion
    context and already inside that count. A full chunk would sample
    silence past the end, so: under 5 s left generate 5 s; up to 9 s
    generate one second more than needed; past that the normal chunk. The
    result stays on the shared AV grid, never uncovers the soundtrack,
    never drops below the window its bridge's after-pin takes, and never
    exceeds the normal chunk length.

    Only called when ``needed > window``: at or below the window the plan
    ends on a closing extend instead (see ``closing_extend_frames``),
    because there is no new audio left for a root to generate.
    """
    from . import nodes_masked
    if needed >= 9 * fr.FPS:
        return C
    target = 5 * fr.FPS if needed < 5 * fr.FPS else needed + fr.FPS
    last = int(nodes_masked.shared_av_snap_nearest(target))
    lo = nodes_masked.shared_av_snap_down(needed)
    floor = (nodes_masked.SHARED_AV_GRID_BASE if lo is None
             else lo if lo >= needed
             else lo + nodes_masked.SHARED_AV_GRID_STEP)
    return min(max(last, floor, window), C)


def closing_extend_frames(needed, C, window):
    """Length of the closing extend: the even chunk that ends the plan.

    Used when ``needed <= window`` -- the soundtrack ends inside the head
    window the last bridge already borrows from where a final root would
    sit, so no root is generated at all. The bridge becomes a one-pin
    masked extend of the last root and must cover the audio from its own
    raw start to the end of the soundtrack: ``C - window + needed``
    frames. Like any masked run it is longer than its window and on the
    shared AV grid; the smallest legal length is chosen, so the closing
    run never samples a chunk of silence past the end. Capped at the
    normal chunk length. The delivered part is ``frames - window``.
    """
    from . import nodes_masked
    want = max(C - window + needed,
               window + nodes_masked.SHARED_AV_GRID_STEP)
    lo = nodes_masked.shared_av_snap_down(want)
    frames = (nodes_masked.SHARED_AV_GRID_BASE if lo is None
              else lo if lo >= want
              else lo + nodes_masked.SHARED_AV_GRID_STEP)
    return min(frames, C)


def geometry(audio_len, chunk_frames, window):
    """Slot sizes and counts for one soundtrack; pure, no I/O."""
    from . import nodes_masked
    window = int(window)
    if not nodes_masked.masked_window_ok(window):
        raise ValueError("chunk plan: bridge window %d is not on the shared "
                         "AV grid (39, 90, 141, ...)." % window)
    if audio_len <= 0:
        raise ValueError("chunk plan: the soundtrack has no length to cover.")
    C = int(nodes_masked.shared_av_snap_nearest(chunk_frames))
    if C <= 2 * window:
        raise ValueError("chunk plan: chunk length %d frames must exceed "
                         "twice the bridge window (%d); raise the chunk "
                         "duration or use window 39." % (C, window))
    L = C
    S = C + L - 2 * window
    # Roots as an indefinitely long soundtrack needs them.
    n_full = 1 if audio_len <= C else -(-(audio_len - C) // S) + 1
    # Audio left past the LAST root's slot: its first W frames are the
    # last bridge's after-pin context, so at or below W that root has
    # nothing new to say and the plan closes on the bridge itself.
    needed = int(audio_len) - (n_full - 1) * S
    closing = n_full >= 2 and needed <= window
    if closing:
        n_roots = n_full - 1
        end = closing_extend_frames(needed, C, window)
        end_start = (n_full - 2) * S + C - window
        return {"audio_frames": int(audio_len), "chunk_frames": C,
                "bridge_frames": L, "window": window, "stride": S,
                "n_roots": n_roots, "n_bridges": n_roots,
                "n_runs": 2 * n_roots, "closing": True,
                "last_root_frames": C, "end_frames": end,
                "end_raw_start": end_start,
                "coverage": end_start + end}
    last = last_root_frames(needed, C, window)
    return {"audio_frames": int(audio_len), "chunk_frames": C,
            "bridge_frames": L, "window": window, "stride": S,
            "n_roots": n_full, "n_bridges": n_full - 1,
            "n_runs": 2 * n_full - 1, "closing": False,
            "last_root_frames": last, "end_frames": None,
            "end_raw_start": None,
            "coverage": (n_full - 1) * S + last}


def slots(base, g):
    """Every slot in the plan, in timeline order (odd, even, odd, ...).

    The final root is the short one (see last_root_frames) when the plan
    ends on a root, and absent altogether when it ends on a closing
    extend: that extend reuses the last bridge's slot and keeps the same
    raw_start and audio anchor, so the plan's geometry does not move.
    """
    C, L, W, S, n = (g["chunk_frames"], g["bridge_frames"], g["window"],
                     g["stride"], g["n_roots"])
    last = g.get("last_root_frames", C)
    out = []
    for j in range(n):
        out.append({"index": 2 * j + 1, "role": "root",
                    "raw_start": base + j * S,
                    "frames": last if j == n - 1 else C})
    for j in range(n - 1):
        out.append({"index": 2 * j + 2, "role": "bridge",
                    "raw_start": base + j * S + C - W, "frames": L,
                    "left": base + j * S, "right": base + (j + 1) * S})
    if g.get("closing"):
        end = int(g["end_frames"])
        left = base + (n - 1) * S
        out.append({"index": 2 * n, "role": "end",
                    "raw_start": left + C - W, "frames": end,
                    "kept": end - W, "left": left})
    return sorted(out, key=lambda s: s["raw_start"])


def generation_order(sl):
    """Root 1, root 2, bridge 2, root 3, bridge 4, root 4, ...

    Two roots open the first gap, then every bridge runs right after the
    root that opens the next one: 1, 3, 2, 5, 4, 7, 6, 9, 8, ... Each
    bridge is still only scheduled once BOTH of its roots precede it. A
    closing extend runs last: it has no right neighbour, so the last root
    is all it waits for.
    """
    roots = [s for s in sl if s["role"] == "root"]
    bridges = [s for s in sl if s["role"] == "bridge"]
    out = roots[:1]
    for j in range(1, len(roots)):
        out.append(roots[j])
        out.append(bridges[j - 1])
    out.extend(s for s in sl if s["role"] == "end")
    return out


def filled_anchors(sequence, identity):
    """{saved raw_start: clip} for this track, plus (origin, total)."""
    from .timeline_audio import sequence_positions, saved_anchor, timeline_origin
    entries, total = sequence_positions(sequence)
    origin = timeline_origin(entries, identity)
    filled = {}
    for e in entries:
        if e.get("gap"):
            continue
        anchor = saved_anchor(e.get("header"), identity)
        if anchor is not None:
            filled[anchor] = e["clip"]
    return filled, origin, total


def _seconds(raw_start, base, frames):
    lo = (raw_start - base) / float(fr.FPS)
    return lo, lo + frames / float(fr.FPS)


def _role_label(role):
    return {"root": "root", "bridge": "bridge",
            "end": "closing extend"}.get(role, role)


def parse_pick(value):
    """The chunk start a regeneration asked for, or None for the next chunk.

    The strip's regenerate button writes ``chunk_pick`` as
    "<raw_start>@<nonce>": the raw audio frame the chunk starts at, plus
    a nonce so pressing it twice is not served from the run cache. A
    bare "<raw_start>" is accepted too, and "" (the widget's normal
    state) means the plan's next chunk. Anything else is an error: it can
    only come from a UI and a server that disagree, and guessing would
    generate the wrong chunk.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    head = text.split("@", 1)[0].strip()
    try:
        raw_start = int(head)
    except ValueError:
        raw_start = None
    if raw_start is None or raw_start < 0:
        raise ValueError(
            "chunk plan: chunk_pick %r is not a chunk start; expected "
            "'<raw_start>' or '<raw_start>@<nonce>' as the timeline "
            "strip's regenerate button writes it (empty = generate the "
            "plan's next chunk)." % (value,))
    return raw_start


def picked_slot(slots, raw_start):
    """The planned slot that starts at ``raw_start`` raw audio frames.

    A pick names a chunk by where it sits on the audio grid, so the same
    value keeps working while the timeline around it changes. It does
    NOT survive a re-plan (another soundtrack or chunk length moves
    every slot), which is what the error says: the strip can draw its
    button again, but only the user can tell whether the old chunk is
    still the one they meant.
    """
    for s in slots:
        if s["raw_start"] == raw_start:
            return s
    starts = sorted(s["raw_start"] for s in slots)
    shown = ", ".join("%d" % s for s in starts[:10])
    if len(starts) > 10:
        shown += ", ... (%d chunks in all)" % len(starts)
    raise ValueError(
        "chunk plan: no chunk starts at raw frame %d; this plan's chunks "
        "start at %s -- it may have been re-planned, so press the chunk's "
        "regenerate button again." % (raw_start, shown))


def _status(g, nxt, done, base, pick=None):
    head = ("chunk plan: %.2f s audio -> %d roots + %d bridges (%d runs), "
            "chunk %.2f s, bridge %.2f s, window %.2f s; %d/%d done"
            % (g["audio_frames"] / float(fr.FPS), g["n_roots"],
               g["n_bridges"], g["n_runs"],
               g["chunk_frames"] / float(fr.FPS),
               g["bridge_frames"] / float(fr.FPS),
               g["window"] / float(fr.FPS), done, g["n_runs"]))
    if g.get("closing"):
        head += ", closing extend %.2f s" % (g["end_frames"] / float(fr.FPS))
    elif g.get("last_root_frames", g["chunk_frames"]) < g["chunk_frames"]:
        head += ", last root %.2f s" % (g["last_root_frames"] / float(fr.FPS))
    if pick is not None:
        # A regeneration is this run's answer even on a complete plan, so
        # it replaces the "next" tail rather than following it.
        lo, hi = _seconds(pick["raw_start"], base, pick["frames"])
        return head + ("; regenerating chunk %d (%s) covering audio "
                       "%.2f-%.2f s" % (pick["index"],
                                        _role_label(pick["role"]), lo, hi))
    if nxt is None:
        return head + ("; plan complete -- the final even chunk is in place; "
                       "further runs append past the plan"
                       if g.get("closing") else
                       "; plan complete -- further runs append past the plan")
    lo, hi = _seconds(nxt["raw_start"], base, nxt["frames"])
    return head + "; next: chunk %d (%s) covering audio %.2f-%.2f s" % (
        nxt["index"], _role_label(nxt["role"]), lo, hi)


def plan(track, sequence, chunk_seconds, window, pick=None):
    """Full plan for the current track + timeline; see module docstring.

    Returns the geometry, every slot, the filled map, the next slot in
    generation order (None when complete), the slot ``pick`` names for
    regeneration (None when this run generates the next chunk) and a
    human status line. A pick changes only WHICH chunk this run emits:
    the plan, and what counts as next, stay put -- regenerating a chunk
    of a complete plan is legal. A soundtrack that ends inside the last
    bridge closes on that even chunk as a single-pin extend instead of
    generating a final root over silence (see ``closing_extend_frames``).
    """
    from .timeline_audio import track_id
    if not track:
        raise ValueError("chunk plan needs a soundtrack: add an audio file "
                         "on the Timeline's audio row.")
    pick = parse_pick(pick)
    identity = track_id(track)
    g = geometry(audio_frames(track), float(chunk_seconds) * fr.FPS, window)
    filled, origin, total = filled_anchors(sequence, identity)
    if filled:
        # The plan is anchored by its own clips, not by the timeline:
        # roots butt-join while bridges are still missing, so the
        # timeline's total grows past the plan and would drift every
        # slot. Saved anchors are absolute positions on the audio grid,
        # immune to where the clips sit. The earliest anchor is either a
        # root (a multiple of the stride) or the first bridge.
        a = min(filled)
        base = (a - (g["chunk_frames"] - g["window"])
                if a % g["stride"] else a)
    else:
        base = origin + total
    sl = slots(base, g)
    nxt = None
    for s in generation_order(sl):
        if s["raw_start"] not in filled:
            nxt = s
            break
    target = None if pick is None else picked_slot(sl, pick)
    done = sum(1 for s in sl if s["raw_start"] in filled)
    g.update({"identity": identity, "base": base, "slots": sl,
              "filled": filled, "next": nxt, "pick": target,
              "status": _status(g, nxt, done, base, target)})
    return g
