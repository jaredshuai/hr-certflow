#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/mutmut_nightly.py
@version 1.1.0

mutmut 2.x 夜跑共享辅助器：本地 runner 与 GitHub Actions 共用同一套最低版本
检查、超时参数组装、缓存完成/范围校验和六类结果导出。只用 Python 标准库。

用法：
    python scripts/mutmut_nightly.py run
    python scripts/mutmut_nightly.py export
"""

import ast
import configparser
import fnmatch
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path


MIN_MUTMUT_VERSION = (2, 5, 1)
RESULT_STATUSES = ('killed', 'timeout', 'survived', 'suspicious', 'skipped', 'untested')
CACHE_PATH = Path('.mutmut-cache')
RUN_OUTPUT_PATH = Path('.mutmut-run-output.txt')
EXPORT_PATH = Path('mutmut-results-export.json')
COMPLETION_MARKER = b'2. Checking mutants'
TRACEBACK_MARKER = b'Traceback (most recent call last)'


class CliError(Exception):
    def __init__(self, message, exit_code=1):
        super().__init__(message)
        self.exit_code = exit_code


def write_err(message):
    stream = getattr(sys.stderr, 'buffer', None)
    data = (message + '\n').encode('utf-8')
    if stream is not None:
        stream.write(data)
        stream.flush()
    else:
        sys.stderr.write(message + '\n')


def write_out(message):
    stream = getattr(sys.stdout, 'buffer', None)
    data = (message + '\n').encode('utf-8')
    if stream is not None:
        stream.write(data)
        stream.flush()
    else:
        sys.stdout.write(message + '\n')


def mutmut_environment():
    env = os.environ.copy()
    env['PYTHONUTF8'] = '1'
    return env


def mutmut_base_command():
    configured = os.environ.get('MUTMUT_BIN')
    executable = configured or shutil.which('mutmut')
    if not executable:
        raise CliError('缺少依赖命令：mutmut（安装 "mutmut>=2.5.1,<3"）')
    if os.name == 'nt' and not re.search(r'\.(?:exe|cmd|bat)$', executable, re.IGNORECASE):
        bash = shutil.which('bash')
        if not bash:
            raise CliError('Windows 上经 bash 调用无扩展名的 mutmut 入口时找不到 bash')
        return [bash, executable]
    return [executable]


def check_mutmut_version(base_command):
    proc = subprocess.run(base_command + ['version'], capture_output=True, text=True, env=mutmut_environment())
    if proc.returncode != 0:
        raise CliError('mutmut version 失败（退出码 %d）：%s' % (
            proc.returncode, (proc.stderr or proc.stdout).strip()))
    match = re.search(r'(?<!\d)(\d+)\.(\d+)\.(\d+)(?!\d)', proc.stdout)
    if not match:
        raise CliError('无法识别 mutmut version 输出：%r' % proc.stdout.strip())
    version = tuple(int(part) for part in match.groups())
    if version < MIN_MUTMUT_VERSION or version[0] != 2:
        raise CliError('mutmut 版本须 >=2.5.1,<3（result-ids 与 .mutmut-cache 契约），当前为 %d.%d.%d' % version)
    return version


def parse_timeout(raw, name):
    if raw is None or raw == '':
        return None
    if not re.match(r'^\d+(?:\.\d+)?$', raw):
        raise CliError('%s 需要非负数值（收到：%s）' % (name, raw))
    return raw


def build_run_arguments():
    args = []
    multiplier = parse_timeout(os.environ.get('MUTMUT_TEST_TIME_MULTIPLIER'), 'MUTMUT_TEST_TIME_MULTIPLIER')
    base = parse_timeout(os.environ.get('MUTMUT_TEST_TIME_BASE'), 'MUTMUT_TEST_TIME_BASE')
    if multiplier is not None:
        args.extend(['--test-time-multiplier', multiplier])
    if base is not None:
        args.extend(['--test-time-base', base])
    return args


def split_config_paths(raw):
    if isinstance(raw, list) and all(isinstance(item, str) for item in raw):
        return [item.strip() for item in raw if item.strip()]
    if isinstance(raw, str):
        return [item.strip() for item in re.split(r'[,:]', raw) if item.strip()]
    raise CliError('mutmut 路径配置必须是单行字符串或字符串数组')


def read_pyproject_paths():
    path = Path('pyproject.toml')
    if not path.is_file():
        return None
    in_section = False
    values = {}
    for raw_line in path.read_text(encoding='utf-8-sig').splitlines():
        line = raw_line.strip()
        if line.startswith('['):
            in_section = line == '[tool.mutmut]'
            continue
        if not in_section or not line or line.startswith('#'):
            continue
        match = re.match(r'^(paths_to_mutate|paths_to_exclude)\s*=\s*(.+)$', line)
        if not match:
            continue
        try:
            values[match.group(1)] = ast.literal_eval(match.group(2))
        except (ValueError, SyntaxError) as err:
            raise CliError('pyproject.toml [tool.mutmut] 的 %s 须为单行 TOML 字符串/数组：%s' % (
                match.group(1), err))
    if 'paths_to_mutate' not in values:
        return None
    return (
        split_config_paths(values['paths_to_mutate']),
        split_config_paths(values.get('paths_to_exclude', []))
    )


def read_setup_cfg_paths():
    path = Path('setup.cfg')
    if not path.is_file():
        return None
    parser = configparser.ConfigParser()
    parser.read(path, encoding='utf-8')
    if not parser.has_section('mutmut') or not parser.has_option('mutmut', 'paths_to_mutate'):
        return None
    return (
        split_config_paths(parser.get('mutmut', 'paths_to_mutate')),
        split_config_paths(parser.get('mutmut', 'paths_to_exclude', fallback=''))
    )


def read_mutation_scope():
    configured = read_pyproject_paths()
    if configured is None:
        configured = read_setup_cfg_paths()
    if configured is None or not configured[0]:
        raise CliError('未读取到 mutmut paths_to_mutate；无法验证缓存是否属于本轮变异范围')
    roots = []
    for raw in configured[0]:
        path = Path(raw)
        if path.is_absolute() or '..' in path.parts:
            raise CliError('paths_to_mutate 仅支持不越出项目根的相对路径：%r' % raw)
        roots.append(path)
    return roots, configured[1]


def open_cache(exit_code=1):
    if not CACHE_PATH.is_file():
        raise CliError('mutmut run 未生成 .mutmut-cache', exit_code)
    try:
        uri = CACHE_PATH.resolve().as_uri() + '?mode=ro'
        conn = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as err:
        raise CliError('.mutmut-cache 无法只读打开：%s' % err, exit_code)
    try:
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'SourceFile', 'Line', 'Mutant'}.issubset(tables):
            raise CliError('.mutmut-cache 损坏或不是有效的 mutmut 2.x SQLite 缓存', exit_code)
        total = conn.execute('SELECT COUNT(*) FROM "Mutant"').fetchone()[0]
        filenames = [row[0] for row in conn.execute('SELECT filename FROM "SourceFile"')]
    except sqlite3.DatabaseError as err:
        raise CliError('.mutmut-cache 损坏或读取失败：%s' % err, exit_code)
    finally:
        conn.close()
    return total, filenames


def path_is_excluded(relative, patterns):
    return any(fnmatch.fnmatch(part, pattern) for part in relative.parts for pattern in patterns)


def cache_scope_errors(filenames, roots, excludes):
    errors = []
    for raw in filenames:
        if not isinstance(raw, str) or not raw:
            errors.append('缓存含空或非字符串 SourceFile.filename')
            continue
        path = Path(raw)
        try:
            relative = path.relative_to(Path('.')) if path.is_absolute() else path
        except ValueError:
            relative = path
        if path.is_absolute() or '..' in relative.parts:
            errors.append('%s 不是项目根内的相对源码路径' % raw)
            continue
        in_scope = False
        for root in roots:
            try:
                relative.relative_to(root)
                in_scope = True
                break
            except ValueError:
                if relative == root:
                    in_scope = True
                    break
        if not in_scope:
            errors.append('%s 不在当前 paths_to_mutate 内' % raw)
        elif path_is_excluded(relative, excludes):
            errors.append('%s 命中当前 paths_to_exclude' % raw)
        elif not relative.is_file():
            errors.append('%s 对应的源码已不存在' % raw)
    return errors


def cache_signature():
    try:
        stat = CACHE_PATH.stat()
        return '%d:%d' % (stat.st_mtime_ns, stat.st_size)
    except FileNotFoundError:
        return 'missing'


def remove_stale_cache():
    for path in (CACHE_PATH, Path(str(CACHE_PATH) + '-wal'), Path(str(CACHE_PATH) + '-shm')):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def exit_meaning(returncode):
    if returncode == 0:
        return '全部变异体被杀死'
    if returncode >= 16:
        return '越界退出码（可能由信号终止）'
    parts = []
    for bit, label in ((1, '致命错误'), (2, '存活变异体'), (4, '超时变异体'), (8, '可疑变异体')):
        if returncode & bit:
            parts.append(label)
    return '|'.join(parts)


def validate_completed_cache(before, returncode, output, scope):
    total, filenames = open_cache(returncode or 1)
    after = cache_signature()
    if COMPLETION_MARKER not in output:
        raise CliError('mutmut run 失败或未完成：输出缺少 "2. Checking mutants" 完成信号', returncode or 1)
    if after == before and returncode != 0 and total == 0:
        raise CliError('mutmut run 非零退出且旧缓存没有任何变异体，拒绝复用', returncode)
    errors = cache_scope_errors(filenames, *scope)
    if errors:
        raise CliError('.mutmut-cache 含当前变异范围之外或已删除的源码：%s' % '；'.join(errors), returncode or 1)
    return after != before, total


def run_mutmut():
    base_command = mutmut_base_command()
    check_mutmut_version(base_command)
    scope = read_mutation_scope()
    for path in (EXPORT_PATH, Path('.mutmut-show-all.txt'), Path('unified-mutation-report.json'), RUN_OUTPUT_PATH):
        try:
            path.unlink()
        except FileNotFoundError:
            pass

    if CACHE_PATH.is_file():
        _, cached_files = open_cache()
        errors = cache_scope_errors(cached_files, *scope)
        if errors:
            write_out('mutmut_nightly: 缓存范围已变化或含已删除源码，删除旧缓存后重跑：' + '；'.join(errors))
            remove_stale_cache()
    before = cache_signature()
    command = base_command + ['run'] + build_run_arguments()
    write_out('mutmut_nightly: invoking ' + shlex.join(command))

    try:
        with RUN_OUTPUT_PATH.open('wb') as capture:
            proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                env=mutmut_environment())
            try:
                for line in proc.stdout:
                    capture.write(line)
                    capture.flush()
                    stream = getattr(sys.stdout, 'buffer', None)
                    if stream is not None:
                        stream.write(line)
                        stream.flush()
                    else:
                        sys.stdout.write(line.decode('utf-8', errors='replace'))
            except Exception:
                proc.kill()
                proc.wait()
                raise
            returncode = proc.wait()
    except OSError as err:
        raise CliError('无法执行 mutmut 或写入 .mutmut-run-output.txt：%s' % err)

    output = RUN_OUTPUT_PATH.read_bytes()
    if returncode != 0 and TRACEBACK_MARKER in output:
        raise CliError('mutmut run 中途崩溃（退出码 %d，输出含 Python traceback）' % returncode, returncode)
    if returncode & 1 or returncode >= 16:
        raise CliError('mutmut run 真实执行失败（退出码 %d：%s）' % (
            returncode, exit_meaning(returncode)), returncode)
    changed, total = validate_completed_cache(before, returncode, output, scope)
    if not changed:
        write_out('mutmut_nightly: 全量命中 .mutmut-cache 缓存未重写（完成信号、SQLite 结构与范围校验通过，mutants=%d）' % total)
    if returncode != 0:
        write_out('mutmut_nightly: mutmut run 退出码 %d（%s）属预期结果，缓存验证通过后继续' % (
            returncode, exit_meaning(returncode)))
    return 0


def export_results():
    base_command = mutmut_base_command()
    check_mutmut_version(base_command)
    scope = read_mutation_scope()
    if not RUN_OUTPUT_PATH.is_file():
        raise CliError('缺少 .mutmut-run-output.txt；先运行 mutmut_nightly.py run，禁止导出陈旧缓存')
    validate_completed_cache(cache_signature(), 0, RUN_OUTPUT_PATH.read_bytes(), scope)
    try:
        EXPORT_PATH.unlink()
    except FileNotFoundError:
        pass

    export = {}
    for status in RESULT_STATUSES:
        proc = subprocess.run(base_command + ['result-ids', status], capture_output=True, text=True,
                       env=mutmut_environment())
        if proc.returncode != 0:
            raise CliError('mutmut result-ids %s 失败（退出码 %d）：%s' % (
                status, proc.returncode, (proc.stderr or proc.stdout).strip()), proc.returncode)
        export[status] = proc.stdout.split()

    tmp_path = EXPORT_PATH.with_name(EXPORT_PATH.name + '.tmp-%d' % os.getpid())
    try:
        with tmp_path.open('w', encoding='utf-8', newline='\n') as handle:
            json.dump(export, handle, indent=2)
            handle.write('\n')
        os.replace(tmp_path, EXPORT_PATH)
    except Exception:
        try:
            tmp_path.unlink()
        except FileNotFoundError:
            pass
        raise
    write_out('mutmut_nightly: 已导出 ' + str(EXPORT_PATH) + '（' + ', '.join(RESULT_STATUSES) + '）')
    return 0


def main(argv):
    if len(argv) != 1 or argv[0] not in ('run', 'export'):
        write_err('Usage: python scripts/mutmut_nightly.py <run|export>')
        return 1
    try:
        return run_mutmut() if argv[0] == 'run' else export_results()
    except CliError as err:
        write_err('Error: ' + str(err))
        return err.exit_code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
