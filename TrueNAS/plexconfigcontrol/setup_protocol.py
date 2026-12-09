"""Structured installer prompts for the desktop wizard, disabled by default."""
import builtins
from collections import deque
import getpass
import json
import os
import re
import sys

PREFIX = 'PCC_SETUP_EVENT:'
_enabled = False
_context = deque(maxlen=24)


def emit(kind, **values):
    if _enabled or os.environ.get('PCC_SETUP_PROTOCOL') == '1':
        sys.__stdout__.write('\n' + PREFIX + json.dumps({'type': kind, **values}, ensure_ascii=False) + '\n')
        sys.__stdout__.flush()


def _ask(text, secret=False, input_kind=None):
    context = '\n'.join(_context)[-6000:]
    choices = re.findall(r'^\s*(\d+)\. (.+\(/mnt/[^\r\n]+\))\s*$', context, re.MULTILINE)
    if secret or not re.search('Numer z listy|Enter a number or a custom path', text):
        choices = []
    confirmation = re.search(r'(?:Wpisz (od nowa|tak), aby|Type (start over|yes) to)', text)
    token = next((value for value in confirmation.groups() if value), None) if confirmation else None
    options = {'input_kind': input_kind} if input_kind else {}
    emit('prompt', message=text, secret=secret, choices=choices, confirmation=token, context=context, **options)
    line = sys.stdin.readline()
    if not line:
        raise EOFError('Desktop installer disconnected')
    reply = json.loads(line)
    if not isinstance(reply, dict) or not isinstance(reply.get('answer'), str):
        raise ValueError('Invalid desktop response')
    answer = reply['answer']
    if '\n' in answer or '\r' in answer or '\x00' in answer:
        raise ValueError('Use a single line of text')
    return answer


def panel_password():
    return _ask('Ustaw hasło do panelu PlexConfigControl.', secret=True, input_kind='password-pair')


def enable():
    global _enabled
    _enabled = True
    os.environ['PCC_SETUP_PROTOCOL'] = '1'
    original_print = builtins.print

    def capture(*args, **kwargs):
        if kwargs.get('file') in (None, sys.stdout, sys.stderr):
            _context.extend(' '.join(map(str, args)).splitlines())
        original_print(*args, **kwargs)

    builtins.print = capture
    builtins.input = _ask
    getpass.getpass = lambda prompt='Password: ', **kwargs: _ask(prompt, secret=True)
    emit('stage', code='CHECK_REQUIREMENTS')


def choose_action(language="pl", *, installed=True):
    entries = ([('aktualizuj', 'Update application', 'Aktualizuj aplikację'),
                ('napraw-polaczenie', 'Repair connection', 'Napraw połączenie')] if installed else
               [('instaluj', 'Install application', 'Zainstaluj aplikację')])
    entries.append(('odinstaluj', 'Complete Uninstall', 'Kompletna deinstalacja'))
    emit('prompt', input_kind='action', message='Wybierz działanie.',
         message_en='Choose an action.', secret=False,
         choices=[[value, en if language == 'en' else pl] for value, en, pl in entries],
         confirmation=None, context='')
    reply = json.loads(sys.stdin.readline())
    if not isinstance(reply, dict) or reply.get('answer') not in {entry[0] for entry in entries}:
        raise ValueError('Choose an installation action')
    return reply['answer']


def confirm_uninstall(summary):
    if not _enabled:
        return input('Wpisz tak, aby usunąć PCC / Type yes to remove PCC: ').strip().lower() in ('yes', 'tak')
    emit('prompt', input_kind='uninstall', confirmation='yes', secret=False, choices=[], context='', inventory=summary,
         message='Usunąć aplikację i należące do niej zasoby PCC? Dane Plex, archiwa, logi i migawki zostaną zachowane.',
         message_en='Remove PCC and its owned resources? Plex data, archives, logs and snapshots will be preserved.')
    reply = json.loads(sys.stdin.readline())
    return isinstance(reply, dict) and reply.get('answer') == 'yes'
