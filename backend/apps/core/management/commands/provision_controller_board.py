"""Offline administrator only. Never pass a credential on the command line."""
import os
from pathlib import Path
import secrets
import subprocess
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from ...mobile_controller import digest
from ...models import (CameraState, Capture, CaptureCommand, ControllerBoard,
                       ControllerTicket, LessonSession, ProcessingTask)

PHYSICAL = ('smartboard_physical_db', '::1', 5432, 'public')
# No secret in the script or command line. DPAPI CurrentUser, exclusive create.
PROTECT = r"""
$ErrorActionPreference='Stop'
$id=[Security.Principal.WindowsIdentity]::GetCurrent()
if (-not ([Security.Principal.WindowsPrincipal]$id).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)) {exit 1}
$root=Join-Path $env:LOCALAPPDATA 'SmartBoardPhysical\BT33C'
$acl=Get-Acl -LiteralPath $root
if ((Get-Item -LiteralPath $root).Attributes -band [IO.FileAttributes]::ReparsePoint) {exit 1}
$allowed=@($id.User.Value,'S-1-5-18')
if ($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $allowed) {exit 1}
foreach ($rule in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])) {
    if ($rule.IdentityReference.Value -notin $allowed) {exit 1}
}
"""
SEAL = r"""
if ($env:WB_OUTPUT) {
    Add-Type -AssemblyName System.Security
    $raw=[Text.Encoding]::ASCII.GetBytes([Console]::ReadLine())
    if ($raw.Length -ne 43) {exit 1}
    $sealed=[Security.Cryptography.ProtectedData]::Protect($raw,$null,'CurrentUser')
    $stream=[IO.File]::Open((Join-Path $root $env:WB_OUTPUT),'CreateNew','Write','None')
    try {$stream.Write($sealed,0,$sealed.Length);$stream.Flush($true)}
    finally {$stream.Dispose()}
}
"""


def protect(filename='', raw=''):
    exe = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    subprocess.run([str(exe), '-NoProfile', '-NonInteractive', '-Command', PROTECT + SEAL],
                   input=(raw + '\n').encode('ascii'), check=True, timeout=15,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   env={**os.environ, 'WB_OUTPUT': filename})


def verify_target(target):
    db = connection.settings_dict
    if (connection.vendor != 'postgresql' or db['NAME'] != target[0]
            or db['HOST'] not in ('localhost', '::1') or int(db['PORT']) != target[2]
            or settings.MOBILE_CONTROLLER_ENABLED):
        raise CommandError('Unexpected configuration')
    with connection.cursor() as cursor:
        cursor.execute('SELECT current_database(),host(inet_server_addr()),inet_server_port(),current_schema()')
        if tuple(cursor.fetchone()) != target:
            raise CommandError('Unexpected database')


@transaction.atomic
def administer(action, board_id, target, deliver):
    verify_target(target)
    # Fail rather than race classroom writers. No changes to lessons or tickets.
    with connection.cursor() as cursor:
        cursor.execute('LOCK TABLE core_camerastate, core_controllerboard, core_lessonsession, '
                       'core_capturecommand, core_capture, core_processingtask, core_controllerticket '
                       'IN SHARE ROW EXCLUSIVE MODE NOWAIT')
    state = CameraState.objects.get(pk=1)
    if (state.armed_session_id or state.arm_generation or state.armed_at or state.expires_at
            or LessonSession.objects.filter(status__in=['draft', 'capturing', 'processing']).exists()
            or CaptureCommand.objects.filter(status__in=['pending', 'processing']).exists()
            or Capture.objects.filter(status__in=['queued', 'processing']).exists()
            or ProcessingTask.objects.filter(status__in=['pending', 'running']).exists()
            or ControllerTicket.objects.filter(expires_at__gt=timezone.now()).exists()):
        raise CommandError('Classroom not idle')
    if action == 'register':
        if board_id is not None:
            raise CommandError('Registration generates its own ID')
        board = ControllerBoard()
    else:
        if not board_id:
            raise CommandError('Board ID required')
        board = ControllerBoard.objects.get(pk=board_id)

    if action in ('register', 'rotate'):
        raw = secrets.token_urlsafe(32)
        board.enabled = False
        board.credential_digest = digest(raw)
        board.save()
        deliver(f'board-{board.pk}-{secrets.token_hex(8)}.dpapi', raw)
    elif action == 'revoke':
        board.enabled = False
        # Non-hex tombstone: no credential can match; rotate before reuse.
        board.credential_digest = '!' + secrets.token_hex(31)
        board.save()
        if state.controller_board_id == board.pk:
            state.controller_board = None
            state.save(update_fields=['controller_board'])
    elif action == 'bind':
        if board.enabled or board.credential_digest.startswith('!') or state.controller_board_id:
            raise CommandError('Revoke existing binding first; target must be disabled')
        state.controller_board = board
        state.save(update_fields=['controller_board'])
    elif action == 'enable':
        if state.controller_board_id != board.pk or board.credential_digest.startswith('!'):
            raise CommandError('Valid binding required')
        board.enabled = True
        board.save(update_fields=['enabled'])
    else:
        raise CommandError('Unknown action')
    return board.pk


class Command(BaseCommand):
    help = 'Elevated local physical classroom administration; identity only.'
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['register', 'bind', 'enable', 'rotate', 'revoke'])
        parser.add_argument('--board-id', type=UUID)
        parser.add_argument('--confirm-database', required=True, choices=[PHYSICAL[0]])

    def handle(self, *args, **opts):
        if (settings.SETTINGS_MODULE != 'smartboard_physical_settings'
                or os.name != 'nt' or connection.force_debug_cursor):
            raise CommandError('Physical Windows settings required')
        try:
            protect()
            board_id = administer(opts['action'], opts['board_id'], PHYSICAL, protect)
        except Exception:
            raise CommandError('Provisioning failed; check target, idle state, ACL and sealed files.') from None
        return f'{opts["action"]} complete: {board_id}'
