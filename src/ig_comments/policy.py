"""Esiti osservati e denominatori: nessun esito certifica la completezza."""
SOURCE_EXHAUSTED = frozenset({
    "observed_reply_threads_exhausted", "observed_controls_exhausted",
    "observed_top_level_exhausted", "observed_stream_exhausted",
    "observed_zero_comments", "observed_count_reached",
})

# Il browser che muore a meta' post, non la fonte che chiude: si ritenta su istanza nuova.
BROWSER_FAULT = frozenset({"collection_error", "replay_error", "reply_replay_error"})


def reachable_count(declared, facebook):
    # Un contatore mancante non vale zero; contatori incoerenti non sono un denominatore.
    if declared == 0 and facebook in (None, 0):
        return 0
    if declared is None or facebook is None or not 0 <= facebook <= declared:
        return None
    return declared - facebook
