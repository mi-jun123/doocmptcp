"""Bounded sender-side admission for individual starts within one ABC round."""

import json
import os
from pathlib import Path
import tempfile
import time

from auto_plan import AutoPaused
from common import read_json, write_json


MAX_STAGE_WAIT_S = 600
MAX_STAGED_LIFETIME_S = 1350
_DEFAULT_WAIT_S = {'A': 10, 'B': 600, 'C': 300}
_POLL_S = 0.2


def stage_state(output, mode):
    if mode not in _DEFAULT_WAIT_S:
        raise ValueError('Invalid stage mode')
    folder = Path(output) / 'stages'
    ready = folder / f'{mode}.ready.json'
    accepted = folder / f'{mode}.accepted.json'
    command = folder / f'{mode}.start.json'
    if not ready.exists():
        return dict(mode=mode, state='NOT_READY', seconds_left=None)

    data = read_json(ready)
    if not isinstance(data, dict) or data.get('mode') != mode or type(data.get('deadline_ns')) is not int:
        raise AutoPaused('STAGE_READY_MARKER_INVALID', mode)
    seconds_left = max(0.0, (data['deadline_ns'] - time.monotonic_ns()) / 1_000_000_000)
    if accepted.exists():
        state = 'ACCEPTED'
    elif seconds_left == 0:
        state = 'EXPIRED'
    elif command.exists():
        if read_json(command) != {'mode': mode}:
            raise AutoPaused('STAGE_START_MARKER_INVALID', mode)
        state = 'QUEUED'
    else:
        state = 'READY'
    return dict(mode=mode, state=state, seconds_left=seconds_left)


def issue_start(output, mode):
    if mode not in ('B', 'C'):
        raise ValueError('Only B or C can be started by marker')
    state = stage_state(output, mode)
    if state['state'] in ('ACCEPTED', 'QUEUED'):
        return state
    if state['state'] != 'READY':
        raise AutoPaused('STAGE_START_' + state['state'], mode)

    folder = Path(output) / 'stages'
    command = folder / f'{mode}.start.json'
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=folder,
                                     prefix=f'.{mode}.', suffix='.tmp', delete=False) as stream:
        temporary = Path(stream.name)
        json.dump({'mode': mode}, stream)
    try:
        state = stage_state(output, mode)
        if state['state'] in ('ACCEPTED', 'QUEUED'):
            return state
        if state['state'] != 'READY':
            raise AutoPaused('STAGE_START_' + state['state'], mode)
        # The privileged controller publishes this mode-only receipt for the sender and SFTP collector.
        temporary.chmod(0o644)
        try:
            os.link(temporary, command)
        except FileExistsError:
            pass  # A concurrent start can publish the same immutable marker.
        state = stage_state(output, mode)
        if state['state'] == 'EXPIRED':
            raise AutoPaused('STAGE_START_EXPIRED', mode)
        return state
    finally:
        temporary.unlink(missing_ok=True)


class StageControl:
    def __init__(self, output, stop, wait_seconds=None):
        if wait_seconds is not None and (isinstance(wait_seconds, bool)
                or not isinstance(wait_seconds, (int, float)) or not 0 < wait_seconds <= MAX_STAGE_WAIT_S):
            raise ValueError(f'Stage wait must be in (0, {MAX_STAGE_WAIT_S}] seconds')
        self.folder = Path(output) / 'stages'
        self.folder.mkdir()
        self.stop = stop
        self.wait_seconds = wait_seconds
        self.admission_deadline_ns = time.monotonic_ns() + MAX_STAGED_LIFETIME_S * 1_000_000_000

    def publish(self, name, fields):
        marker = self.folder / name
        if marker.exists():
            raise AutoPaused('STAGE_ALREADY_PUBLISHED', fields['mode'])
        temporary = marker.with_suffix('.tmp')
        write_json(temporary, fields)
        temporary.rename(marker)

    def __call__(self, mode):
        if mode not in _DEFAULT_WAIT_S:
            raise ValueError('Invalid stage mode')
        if self.stop.is_set():
            raise AutoPaused('CLOUD_WORKFLOW_CANCELLED')

        opened_ns = time.monotonic_ns()
        wait_seconds = _DEFAULT_WAIT_S[mode] if self.wait_seconds is None else self.wait_seconds
        deadline_ns = min(opened_ns + round(wait_seconds * 1_000_000_000), self.admission_deadline_ns)
        command = self.folder / f'{mode}.start.json'
        if command.exists():
            raise AutoPaused('STAGE_START_BEFORE_READY', mode)
        self.publish(f'{mode}.ready.json', dict(
            mode=mode, ready_monotonic_ns=opened_ns, deadline_ns=deadline_ns,
            start_source='launch' if mode == 'A' else 'marker',
        ))
        while not self.stop.is_set():
            current_ns = time.monotonic_ns()
            if current_ns >= deadline_ns:
                raise AutoPaused('STAGE_START_TIMEOUT', mode)
            if mode == 'A' or command.exists():
                if mode != 'A':
                    try:
                        if read_json(command) != {'mode': mode}:
                            raise ValueError('mode mismatch')
                    except (OSError, ValueError) as exc:
                        raise AutoPaused('STAGE_START_MARKER_INVALID', mode) from exc
                self.publish(f'{mode}.accepted.json', dict(
                    mode=mode, accepted_monotonic_ns=current_ns,
                ))
                return
            self.stop.wait(min(_POLL_S, (deadline_ns - current_ns) / 1_000_000_000))
        raise AutoPaused('CLOUD_WORKFLOW_CANCELLED')
