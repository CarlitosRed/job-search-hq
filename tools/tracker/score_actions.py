"""Convert an interview-likelihood score to the tracker's action label."""
from decimal import Decimal, ROUND_HALF_UP

ACTIONS = ('Apply now', 'Worth applying', 'Only with a reason', 'Worth a look', 'Skip')


def score_action(raw, place='ok'):
    score = float(Decimal(str(max(1, min(5, raw)))).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP))
    for minimum, action in zip((4.5, 4.0, 3.5, 3.0, 1.0), ACTIONS):
        if score >= minimum:
            return score, 'Skip' if place == 'out' else action
