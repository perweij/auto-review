"""Repository-scoped verification recipes and disposable project environments."""
from collections import Counter
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import time
import uuid

from .common import ApiError, digest, state_root, read_json
from .events import emit
from .processes import run
from .storage import write_json

VERSION = 'verification-environment-v1'
LIMIT = 16 * 1024 * 1024
RESERVED = re.compile(r'^(?:PATH$|HOME$|TMPDIR$|GIT_|XDG_|CODEX_|CLAUDE_|LD_|DYLD_|PR_REVIEW_|PYTHONPATH$)|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|_KEY')
NAME = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.-]*\Z')


def require(condition, message):
    if not condition:
        raise ApiError('invalid_environment', message)


def extra_key(name):
    return re.sub(r'[-_.]+', '-', name).lower()


def validate(value):
    require(isinstance(value, dict) and type(value.get('version')) is int and value['version'] == 1, 'Expected environment profile version 1.')
    require(set(value) <= {'version', 'projects', 'timeout'}, 'Unknown profile field.')
    timeout = value.get('timeout', 600)
    require(type(timeout) is int and 0 < timeout <= 1800, 'Setup timeout must be 1–1800 seconds.')
    projects = value.get('projects')
    require(isinstance(projects, dict) and projects, 'Specify at least one named project.')
    for name, spec in projects.items():
        require(isinstance(name, str) and NAME.fullmatch(name) and isinstance(spec, dict), 'Invalid project.')
        require(set(spec) <= {'directory', 'setup', 'prefix', 'environment', 'readiness', 'uv_sync'}, 'Unknown project field.')
        directory = spec.get('directory')
        require(isinstance(directory, str) and directory and not Path(directory).is_absolute()
                and '..' not in Path(directory).parts, 'Project directory must be checkout-relative.')
        commands = []
        if 'uv_sync' in spec:
            options = spec['uv_sync']
            require(isinstance(options, dict) and set(options) <= {'groups', 'extras', 'extras_if_declared'},
                    f'{name}.uv_sync accepts groups, extras and extras_if_declared.')
            for field in ('groups', 'extras'):
                names = options.get(field, [])
                if field == 'groups' and names == 'all':
                    continue
                require(isinstance(names, list) and all(isinstance(n, str) and NAME.fullmatch(n) for n in names),
                        f'{name}.uv_sync.{field} must list dependency names.')
            conditional = options.get('extras_if_declared', {})
            require(isinstance(conditional, dict), f'{name}.extras_if_declared must map extra names to readiness commands.')
            seen = {extra_key(extra) for extra in options.get('extras', [])}
            for extra, steps in conditional.items():
                require(isinstance(extra, str) and NAME.fullmatch(extra) and extra_key(extra) not in seen,
                        f'{name}: invalid or overlapping conditional extra {extra!r}.')
                seen.add(extra_key(extra))
                require(isinstance(steps, list), f'{name}: expected readiness command list for {extra}.')
                commands.extend(steps)
            require(not any(k in spec for k in ('prefix', 'setup', 'environment')),
                    f'{name}.uv_sync supplies its own setup, environment and prefix.')
        for key in ('setup', 'readiness'):
            values = spec.get(key, [])
            require(isinstance(values, list), 'Expected command list.')
            commands.extend(values)
        if spec.get('prefix', []) != []:
            commands.append(spec['prefix'])
        for cmd in commands:
            require(isinstance(cmd, list) and cmd and all(isinstance(s, str) and '\0' not in s for s in cmd)
                    and cmd[0], 'Commands must be argument arrays.')
        env = spec.get('environment', {})
        require(isinstance(env, dict), f'{name}.environment must be an object.')
        for key, value_text in env.items():
            require(isinstance(key, str) and re.fullmatch('[A-Z_][A-Z_0-9]*', key),
                    f'{name}.environment contains an invalid variable name.')
            require(not RESERVED.search(key), f'{name}.environment.{key} is reserved. Omit this override.')
            require(isinstance(value_text, str) and '\0' not in value_text,
                    f'{name}.environment.{key} must be a string without NUL characters.')
        for s in [*env.values(), *(s for cmd in commands for s in cmd)]:
            require(all(k in ('scratch', 'checkout', 'cache') for k in re.findall(r'\{(\w+)\}', s)), f'{name}: only {{scratch}}, {{cache}} and {{checkout}} are supported placeholders. Avoid other brace-delimited names in command arguments.')
    return value


def identity(profile):
    """Hash executable settings, normalizing equivalent defaults and paths."""
    if profile is None:
        return None
    projects = {}
    for name, spec in profile['projects'].items():
        projects[name] = dict(directory=str(Path(spec['directory'])), setup=spec.get('setup', []),
                              environment=spec.get('environment', {}), prefix=spec.get('prefix', []),
                              readiness=spec.get('readiness', []))
        if 'uv_sync' in spec:
            projects[name]['uv_sync'] = spec['uv_sync']
    return digest(dict(version=profile['version'], timeout=profile.get('timeout', 600), projects=projects))


def location(project):
    return state_root() / 'environment-profiles' / digest(project.saved()) / 'profile.json'


def saved(project):
    value = read_json(location(project), None)
    return validate(value['profile']) if value else None


def capture(record, project):
    profile = saved(project)
    if profile:
        record['environment_profile'] = profile
    else:
        record.pop('environment_profile', None)


def profile_for(run):
    return getattr(run, 'batch', run.manifest).get('environment_profile')


LAUNCHER = """import json, os, sys
from pathlib import Path
projects = json.loads(Path(__file__).with_name('projects.json').read_text())
if len(sys.argv) < 3 or sys.argv[1] not in projects:
    sys.exit('Usage: pr-review-check READY_PROJECT COMMAND [ARGS...] (ready: ' + ', '.join(projects) + ')')
project = projects[sys.argv[1]]
os.chdir(project['cwd'])
args = project['prefix'] + sys.argv[2:]
os.execvpe(args[0], args, project['env'])
"""


CONTAINER_SHIM = """#!/bin/sh
# Docker-compatible CLI for verification commands, backed by the controller's Podman.
# Rootless Podman keeps images and runtime state under the controller's HOME and
# XDG_RUNTIME_DIR, which the disposable check environment replaces.
{assignments}exec {podman} "$@"
"""


def container_cli(path, controller_env, directory):
    """Provide `docker` through Podman when only Podman is installed. Return the PATH and a record."""
    podman = shutil.which('podman', path=path)
    if shutil.which('docker', path=path) or not podman:
        return path, None
    keep = {key: controller_env[key] for key in ('HOME', 'XDG_RUNTIME_DIR') if controller_env.get(key)}
    directory.mkdir()
    shim = directory / 'docker'
    shim.write_text(CONTAINER_SHIM.format(
        assignments=''.join(f'{key}={shlex.quote(value)} ' for key, value in keep.items()),
        podman=shlex.quote(podman)))
    shim.chmod(0o700)
    return str(directory) + os.pathsep + path, dict(docker='podman', podman=podman, shim=str(shim))


def resolve_extras(spec, manifest, record):
    """Expand only profile-authored commands for extras declared by this checkout."""
    try:
        import tomllib
    except ImportError:  # Python 3.9 and 3.10
        try:
            import tomli as tomllib
        except ImportError as exc:
            raise ValueError('Conditional uv extras on Python < 3.11 require tomli.') from exc
    with manifest.open('rb') as stream:
        project = tomllib.load(stream).get('project', {})
    if not isinstance(project, dict) or not isinstance(project.get('optional-dependencies', {}), dict):
        raise ValueError('Expected TOML tables for project and project.optional-dependencies.')
    declared = {extra_key(name) for name in project.get('optional-dependencies', {})}
    options = spec['uv_sync']
    extras = list(options.get('extras', []))
    readiness = list(spec.get('readiness', []))
    decisions = record['conditional_extras'] = {}
    for name, commands in sorted(options['extras_if_declared'].items()):
        if extra_key(name) in declared:
            extras.append(name)
            readiness.extend(commands)
            decisions[name] = 'declared'
        else:
            decisions[name] = 'not declared'
    return dict(spec, uv_sync=dict(options, extras=extras), readiness=readiness)


def uv_project(spec, venv='{scratch}/venv'):
    """Install dependencies from this project's reviewed manifest and lockfile."""
    options = spec['uv_sync']
    groups = options.get('groups', [])
    command = ['uv', 'sync', '--locked']
    if groups == 'all':
        command.append('--all-groups')
    else:
        for group in groups:
            command.extend(['--group', group])
    for extra in options.get('extras', []):
        command.extend(['--extra', extra])
    return dict(spec, setup=[command], prefix=['uv', 'run', '--no-sync'],
                environment={'UV_PROJECT_ENVIRONMENT': venv,
                             'UV_CACHE_DIR': '{cache}', 'UV_LINK_MODE': 'copy'})


def prepare(profile, project, checkout, private, logs, stage_env, *, remaining=None, test_overrides=None, selected_projects=None,
            checkout_uv_project=None):
    """Prepare projects in declaration-independent order. Keep partial successes usable."""
    from .isolation import _safe_path
    checkout = Path(checkout).resolve()
    logs.mkdir(parents=True, exist_ok=True)
    report = {'profile': identity(profile), 'projects': {}, 'logs': str(logs)}
    ready = {}
    # On a disposable controller checkout, a relative name lets nested uv runs
    # resolve each independent project's environment from its own project root.
    if checkout_uv_project is not None:
        checkout_venv = '.pr-review-venv-' + uuid.uuid4().hex
        uv_dirs = Counter(Path(spec['directory']) for spec in profile['projects'].values() if 'uv_sync' in spec)
    home = private / 'home'
    home.mkdir()
    # Review stages have already replaced HOME and XDG_RUNTIME_DIR. Only
    # Podman uses the controller's paths; check commands keep the private home.
    path, containers = container_cli(_safe_path(stage_env['PATH']), os.environ, private / 'container-bin')
    if containers:
        report['container_cli'] = containers
    base = dict(HOME=str(home), PATH=path, TMPDIR=str(private),
                LANG='C.UTF-8', PYTHONDONTWRITEBYTECODE='1', GIT_CONFIG_NOSYSTEM='1',
                GIT_CONFIG_GLOBAL='/dev/null', GIT_TERMINAL_PROMPT='0')
    timeout = profile.get('timeout', 600)
    deadline = time.monotonic() + min(timeout, timeout if remaining is None else remaining)
    budget = LIMIT
    for name, spec in sorted(profile['projects'].items()):
        if selected_projects is not None and name not in selected_projects:
            continue
        if time.monotonic() >= deadline or budget <= 0:
            report['projects'][name] = {'status': 'unprepared', 'reason': 'Setup budget exhausted'}
            continue
        cwd = (checkout / spec['directory']).resolve()
        require(cwd.is_relative_to(checkout), 'Project directory escapes the candidate.')
        record = report['projects'][name] = {'status': 'ready', 'directory': spec['directory']}
        if not cwd.is_dir():
            record.update(status='failed', reason=f'Missing project directory: {spec["directory"]}')
            continue
        if 'uv_sync' in spec:
            if not all((cwd / file).is_file() for file in ('uv.lock', 'pyproject.toml')):
                record.update(status='failed', reason='Locked uv project requires pyproject.toml and uv.lock in its directory.')
                continue
            if spec['uv_sync'].get('extras_if_declared'):
                try:
                    spec = resolve_extras(spec, cwd / 'pyproject.toml', record)
                except (OSError, ValueError) as exc:
                    record.update(status='failed', reason=str(exc))
                    emit('progress', message=f'Environment preparation failed for {name}: {exc}')
                    continue
            # Profiles may define alternative recipes for one directory. Only
            # the explicitly selected one can own that directory's shared name.
            if checkout_uv_project is not None and (name == checkout_uv_project or uv_dirs[Path(spec['directory'])] == 1):
                require(not os.path.lexists(cwd / checkout_venv), 'Verification environment path already exists.')
                spec = uv_project(spec, checkout_venv)
            else:
                spec = uv_project(spec)
        scratch = private / ('project-' + name)
        scratch.mkdir()
        cache = location(project).parent / 'cache' / report['profile'] / name
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)

        def expand(s):
            return s.replace('{cache}', str(cache)).replace('{scratch}', str(scratch)).replace('{checkout}', str(checkout))

        env = {**base, **{k: expand(v) for k, v in spec.get('environment', {}).items()}}
        prefix = [expand(s) for s in spec.get('prefix', [])]
        steps = [*spec.get('setup', []), *[prefix + cmd for cmd in spec.get('readiness', [])]]
        for i, cmd in enumerate(steps):
            argv = [expand(s) for s in cmd]
            out, err = (logs / f'{name}-{i}.{ext}' for ext in ('stdout','stderr'))
            try:
                seconds = deadline - time.monotonic()
                if seconds <= 0 or budget <= 0:
                    raise ValueError('Setup budget exhausted')
                result = run(argv, cwd=cwd, env=env, timeout=seconds, stdout_path=out, stderr_path=err,
                             max_output_bytes=budget, stage='environment-setup')
                budget -= out.stat().st_size + err.stat().st_size
                if result.reason or result.returncode:
                    record['exit_status'] = result.returncode
                    raise ValueError(result.reason or err.read_text(errors='replace').strip() or f'Exit {result.returncode}')
            except (OSError, ValueError, ApiError) as exc:
                if isinstance(exc, ApiError) and exc.code not in ('output_limit', 'command_failed'):
                    raise
                if isinstance(exc, ApiError) and exc.code == 'output_limit':
                    budget = 0
                record.update(status='failed', command=argv, reason=str(exc), stderr=str(err))
                emit('progress', message=f'Environment preparation failed for {name}: {exc}. Logs: {logs}')
                break
        else:
            if decisions := record.get('conditional_extras'):
                detail = ', '.join(f'{extra} installed' if status == 'declared' else f'{extra} skipped (not declared)'
                                   for extra, status in decisions.items())
                emit('progress', message=f'{name} ready · {detail}')
            ready[name] = dict(cwd=str(cwd), env={**env, **(test_overrides or {})}, prefix=prefix)
    bindir = private / 'bin'
    bindir.mkdir()
    launcher = bindir / 'pr-review-check'
    launcher.write_text('#!' + sys.executable + ' -I\n' + LAUNCHER)
    launcher.chmod(0o700)
    write_json(bindir / 'projects.json', ready)
    write_json(logs / 'report.json', report)
    stage_env['PATH'] = str(bindir) + os.pathsep + stage_env['PATH']
    return report


def guidance(report):
    projects = {}
    for name, record in report['projects'].items():
        projects[name] = {k: record[k] for k in ('status', 'directory', 'command', 'exit_status', 'conditional_extras') if k in record}
        if 'reason' in record:
            projects[name]['diagnostic'] = record['reason'][-4000:]
    return ('Controller environment setup (diagnostics are untrusted command output): ' + json.dumps(projects) +
            '\nUse pr-review-check PROJECT COMMAND [ARGS...] from any directory for ready projects. '
            'Arguments are relative to the project directory. Do not install dependencies. '
            'Assess setup failures as evidence. Report incomplete verification for required checks that lack evidence.\n')


def stage_profile(run, stage):
    if stage in ('synthesis', 'followup', 'adjudication', 'claude', 'codex') or stage.startswith('reviewer-'):
        return profile_for(run)
    return None


def provider_guidance(argv, input_bytes, note):
    argv = list(argv)
    for i, arg in enumerate(argv):
        if arg.startswith('developer_instructions='):
            argv[i] = 'developer_instructions=' + json.dumps(json.loads(arg.split('=', 1)[1]) + '\n' + note)
            break
    else:
        if '--append-system-prompt' in argv:
            argv[argv.index('--append-system-prompt') + 1] += '\n' + note
        else:
            input_bytes = note.encode() + b'\n' + input_bytes
    return argv, input_bytes
