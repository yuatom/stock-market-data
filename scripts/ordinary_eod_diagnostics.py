"""Fixed diagnostic vocabulary for stops before data-provider requests."""
from pathlib import Path
import sys


_PHASES = {
    'schedule': {
        'entrypoint_setup', 'identity', 'schedule_run_receipt', 'time_window',
        'session_policy', 'store_snapshot', 'current_authority',
        'gap_classification', 'reservation', 'admission_held', 'boundary',
    },
    'pre_catchup': {
        'classify_setup', 'classify_event_read', 'classify_event_origin',
        'completed_event_identity', 'origin_context', 'origin_run_jobs_read',
        'origin_run_identity', 'origin_job_evidence', 'origin_control_read',
        'origin_control_validation', 'classify_output',
    },
}


def emit_hold(lane, phase, *, env):
    """Emit only checked literals; missing telemetry cannot affect admission."""
    if lane not in _PHASES or phase not in _PHASES[lane]:
        return
    message = f'ORDINARY_EOD_HOLD: {lane}/{phase}'
    try:
        print(message, file=sys.stderr)
    except (OSError, ValueError):
        pass
    path = env.get('GITHUB_STEP_SUMMARY')
    if path:
        # The Actions runner supplies a per-step file. The private Store
        # wrapper still suppresses both output streams; never relay them.
        try:
            with Path(path).open('a', encoding='ascii') as summary:
                summary.write(f'`{message}`\n')
        except (OSError, ValueError):
            pass
