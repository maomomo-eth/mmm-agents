"""部署和构建回归；夹具自动清理，不改工作仓库的 Git 状态。"""
import os
import json
import pty
from pathlib import Path
import shutil
import shlex
import signal
import stat
import subprocess
import sys
import tempfile
import time
import re
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]


class ScriptsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="agents-regression-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        for name in ("build.sh", "deploy-agents.sh", "AGENTS-LINUX.md", "AGENTS-MAC.md"):
            shutil.copy2(REPO / name, self.repo / name)
        shutil.copytree(REPO / "src", self.repo / "src")
        self.codex = self.home / ".codex"
        self.target = self.codex / "AGENTS.md"
        self.tmpdir = self.root / "tmp"
        self.tmpdir.mkdir()
        self.env = {"HOME": str(self.home), "PATH": os.environ["PATH"], "TMPDIR": str(self.tmpdir)}
        self.default_profile = "AGENTS-MAC.md" if sys.platform == "darwin" else "AGENTS-LINUX.md"
        self.perl_path_count = 0

    def deploy(self, *args, ok=True, env=None, cwd=None):
        # 不继承 AGENT_REPO_DIR、AGENTS_PROFILE、CODEX_HOME 等调用者变量。
        values = self.env if env is None else env
        command = ["env", "-i", *(f"{k}={v}" for k, v in values.items()),
                   "bash", str(self.repo / "deploy-agents.sh"), *args]
        result = subprocess.run(command, cwd=cwd, capture_output=True, text=True, encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def build(self, *args, ok=True, extra_env=None):
        env = dict(self.env, **(extra_env or {}))
        result = subprocess.run(["bash", str(self.repo / "build.sh"), *args], env=env,
                                capture_output=True, text=True, encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode == 0, ok, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def fake_tool(self, name, body):
        directory = self.root / "bin"
        directory.mkdir(exist_ok=True)
        tool = directory / name
        tool.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        tool.chmod(0o755)
        self.env["PATH"] = str(directory) + ":" + os.environ["PATH"]

    def fake_atomic_mv(self, before="", after=""):
        # 在真正的 rename 前后注入故障；BSD 上模拟 -T，保持夹具可跨平台运行。
        mv = shutil.which("mv")
        help_result = subprocess.run([mv, "--help"], capture_output=True)
        if b"-T" in help_result.stdout + help_result.stderr:
            rename = f'{shlex.quote(mv)} "$@"'
        else:
            rename = f'{shlex.quote(sys.executable)} -c \'import os, sys; os.replace(sys.argv[1], sys.argv[2])\' "$2" "$3"'
        self.fake_tool("mv", 'if [ "$1" = --help ]; then printf "%s\\n" "-T"; exit 0; fi\n'
                       f'if [ "$1" != -fT ]; then exec {shlex.quote(mv)} "$@"; fi\n'
                       'if [ "$2" = -- ]; then shift; shift; set -- -fT "$@"; fi\n'
                       + before + '\n' + rename + ' || exit $?\n' + after)
        # 无备份发布使用 link，不再经过 mv；将相同故障注入真正的创建函数前后。
        # 保持子进程形态，继续覆盖创建成功后子进程被信号终止的回滚。
        script = self.repo / "build.sh"
        source = script.read_text(encoding="utf-8")
        if not hasattr(self, "atomic_create_function"):
            function = "atomic_create_file() {" + source.split("atomic_create_file() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
            self.atomic_create_function = function
            wrapper = self.root / "atomic-create-test.sh"
            source = source.replace(function, f'atomic_create_file() {{ bash {shlex.quote(str(wrapper))} "$1" "$2" "${{3:-}}"; }}\n', 1)
            script.write_text(source, encoding="utf-8")
        # 已有构建产物也改为真实 build_file_state commit，不再经 mv。
        source = script.read_text(encoding="utf-8")
        if not hasattr(self, "build_state_function"):
            function = "build_file_state() {" + source.split("\nbuild_file_state() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
            self.build_state_function = function
            commit_wrapper = self.root / "build-commit-test.sh"
            stub = function.replace("build_file_state()", "build_file_state_actual()", 1)
            stub += ('build_file_state() {\n  if [ "$1" = commit ]; then\n'
                     f'    bash {shlex.quote(str(commit_wrapper))} "$@"\n'
                     '  else build_file_state_actual "$@"; fi\n}\n')
            script.write_text(source.replace(function, stub, 1), encoding="utf-8")
        commit_wrapper = self.root / "build-commit-test.sh"
        commit_wrapper.write_text(self.build_state_function + '\nset -- -fT "$3" "$2" "$4" "${5:-}"\n'
                                  + before + '\nbuild_file_state commit "$3" "$2" "$4" "${5:-}" || exit $?\n'
                                  + after + '\n', encoding="utf-8")
        wrapper = self.root / "atomic-create-test.sh"
        wrapper.write_text(self.atomic_create_function + '\nset -- -fT "$1" "$2" "${3:-}"\n' + before + '\n'
                           'atomic_create_file "$2" "$3" "$4" || exit $?\n' + after + '\n', encoding="utf-8")
        # 部署的提交也走真实解释器；state 调用保持原状，commit 前后注入相同故障。
        deploy = self.repo / "deploy-agents.sh"
        source = deploy.read_text(encoding="utf-8")
        if not hasattr(self, "deployment_function"):
            function = "deployment_file() {" + source.split("\ndeployment_file() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
            self.deployment_function = function
            prelude_start = source.index("probe_mv_t() {")
            prelude_end = source.index("\ndeployment_file() {")
            self.deployment_prelude = 'warn() { printf "%s\\n" "$*" >&2; };\nMV_SUPPORTS_T=1\n' + source[prelude_start:prelude_end] + "\n"
            create = "atomic_create_file() {" + source.split("atomic_create_file() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
            self.deployment_create_function = create
            commit_wrapper = self.root / "deployment-commit-test.sh"
            stub = function.replace("deployment_file()", "deployment_file_actual()", 1)
            stub += ('deployment_file() {\n  if [ "$1" = commit ]; then\n'
                     f'    bash {shlex.quote(str(commit_wrapper))} "$@"\n'
                     '  else deployment_file_actual "$@"; fi\n}\n')
            source = source.replace(function, stub, 1)
            function = "atomic_create_file() {" + source.split("atomic_create_file() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
            deploy_create = self.root / "deploy-create-test.sh"
            source = source.replace(function, f'atomic_create_file() {{ bash {shlex.quote(str(deploy_create))} "$1" "$2" "${{3:-}}" "${{4:-}}"; }}\n', 1)
            deploy.write_text(source, encoding="utf-8")
        deploy_create = self.root / "deploy-create-test.sh"
        deploy_create.write_text(self.deployment_create_function + '\nMV_SUPPORTS_T=1; set -- -fT "$1" "$2" "${3:-}" "${4:-}"\n' + before + '\n'
                                 'atomic_create_file "$2" "$3" "$4" "$5" || exit $?\n' + after + '\n', encoding="utf-8")
        commit_wrapper = self.root / "deployment-commit-test.sh"
        commit_wrapper.write_text(self.deployment_prelude + self.deployment_function + '\nset -- -fT "$3" "$2" "$4" "$5" "${6:-}" "${7:-}"\n'
                                  + before + '\ndeployment_file commit "$3" "$2" "$4" "$5" "${6:-}" "${7:-}" || exit $?\n'
                                  + after + '\n', encoding="utf-8")

    def pause_mktemp_before_output(self, match, marker, release):
        # 文件已创建、尚未输出路径时停住；完整标记用原子替换交给测试进程。
        code = ('import os, sys, time\nfrom pathlib import Path\n'
                'created, marker, release = sys.argv[1:]\n'
                'waiting = Path(marker + ".tmp")\n'
                'waiting.write_text(created, encoding="utf-8")\n'
                'os.replace(waiting, marker)\n'
                'while not Path(release).exists(): time.sleep(0.01)\n'
                'print(created, flush=True)\n')
        self.fake_tool("mktemp", f'created="$({shlex.quote(shutil.which("mktemp"))} "$@")" || exit $?\n'
                       f'if {match}; then exec {shlex.quote(sys.executable)} -c {shlex.quote(code)} '
                       f'"$created" {shlex.quote(str(marker))} {shlex.quote(str(release))}; fi\n'
                       'printf "%s\\n" "$created"\n')

    def instrument_prepare_event(self, helper, executable, marker, release=None, signame=None, deploy=False, suffix=""):
        self.env["PREPARE_EVENT_MARKER"] = str(marker)
        if release is not None: self.env["PREPARE_EVENT_RELEASE"] = str(release)
        if helper == "perl":
            value = "$candidate" if deploy else "$path"
            needle = ('          print "$candidate\\n$proof\\n$created_owner";' if deploy else
                      '          print "$path\\n$proof\\n" . substr(metadata(@finished), 5) . "\\n$owner"; 1;')
            hook = ('open(my $mark, ">", $ENV{PREPARE_EVENT_MARKER} . ".tmp") or die $!; '
                    'print {$mark} ' + value + '; close($mark); '
                    'rename($ENV{PREPARE_EVENT_MARKER} . ".tmp", $ENV{PREPARE_EVENT_MARKER}) or die $!; ')
            if signame: hook += 'kill "' + signame + '", $ENV{BUILD_TEST_CHILD_PID}; '
            if release is not None: hook += 'while (!-e $ENV{PREPARE_EVENT_RELEASE}) { select(undef, undef, undef, 0.01); } '
        else:
            value = "candidate" if deploy else "path"
            needle = ('        sys.stdout.write(candidate + "\\n" + proof + "\\n" + created_owner)' if deploy else
                      '        sys.stdout.write(path + "\\n" + proof + "\\n" + metadata(finished)[5:] + "\\n" + owner)')
            hook = ('        import signal, time\n'
                    '        with open(os.environ["PREPARE_EVENT_MARKER"] + ".tmp", "w", encoding="utf-8") as marker: marker.write(' + value + ')\n'
                    '        os.replace(os.environ["PREPARE_EVENT_MARKER"] + ".tmp", os.environ["PREPARE_EVENT_MARKER"])\n')
            if signame: hook += '        os.kill(int(os.environ["BUILD_TEST_CHILD_PID"]), signal.SIG' + signame + ')\n'
            if release is not None: hook += '        while not os.path.exists(os.environ["PREPARE_EVENT_RELEASE"]): time.sleep(0.01)\n'
        wrapper = self.root / "prepare-event.py"
        wrapper.write_text('import os, sys\na=sys.argv[1:]\n'
                           f'if len(a)>3 and a[2]=="prepare" and a[3].endswith({suffix!r}):\n'
                           f'    needle={needle!r}\n'
                           '    if needle not in a[1]: raise RuntimeError("缺少真实准备返回点")\n'
                           f'    a[1]=a[1].replace(needle, {hook!r}+needle, 1)\n'
                           f'os.execv({executable!r}, [{executable!r}, *a])\n', encoding="utf-8")
        self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')

    def instrument_backup_event(self, helper, executable, marker, release=None, signame=None):
        self.env["BACKUP_EVENT_MARKER"] = str(marker)
        if release is not None: self.env["BACKUP_EVENT_RELEASE"] = str(release)
        if helper == "perl":
            needle = '          print "$src\\n$backup_state\\n$owner"; 1;'
            hook = ('open(my $mark, ">", $ENV{BACKUP_EVENT_MARKER} . ".tmp") or die $!; '
                    'print {$mark} $src; close($mark); '
                    'rename($ENV{BACKUP_EVENT_MARKER} . ".tmp", $ENV{BACKUP_EVENT_MARKER}) or die $!; ')
            if signame: hook += 'kill "' + signame + '", $ENV{BUILD_TEST_CHILD_PID}; '
            if release is not None: hook += 'while (!-e $ENV{BACKUP_EVENT_RELEASE}) { select(undef, undef, undef, 0.01); } '
        else:
            needle = '        sys.stdout.write(src + "\\n" + backup_state + "\\n" + owner)'
            hook = ('        import signal, time\n'
                    '        with open(os.environ["BACKUP_EVENT_MARKER"] + ".tmp", "w", encoding="utf-8") as marker: marker.write(src)\n'
                    '        os.replace(os.environ["BACKUP_EVENT_MARKER"] + ".tmp", os.environ["BACKUP_EVENT_MARKER"])\n')
            if signame: hook += '        os.kill(int(os.environ["BUILD_TEST_CHILD_PID"]), signal.SIG' + signame + ')\n'
            if release is not None: hook += '        while not os.path.exists(os.environ["BACKUP_EVENT_RELEASE"]): time.sleep(0.01)\n'
        wrapper = self.root / "backup-event.py"
        wrapper.write_text('import os, sys\na=sys.argv[1:]\n'
                           f'if len(a)>2 and a[2]=="backup":\n'
                           f'    needle={needle!r}\n'
                           '    if needle not in a[1]: raise RuntimeError("缺少备份事件注入点")\n'
                           f'    a[1]=a[1].replace(needle, {hook!r} + needle, 1)\n'
                           f'os.execv({executable!r}, [{executable!r}, *a])\n', encoding="utf-8")
        self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')

    def restricted_rename_path(self):
        # 不通过解释器 stub 冒充“缺失”；PATH 中确实没有 Perl/Python。
        directory = self.root / "restricted-bin"
        directory.mkdir()
        for name in ("bash", "mktemp", "rm", "mkdir", "cp", "cat", "chmod", "cmp",
                     "ls", "readlink", "tr", "tail", "od", "awk", "date",
                     "diff", "head", "grep", "wc", "sed", "ln", "cksum", "dd", "sha256sum"):
            executable = (shutil.which("gdd") or shutil.which("dd")) if name == "dd" else shutil.which(name)
            if executable:
                (directory / name).symlink_to(executable)
        # 固定只读探测结果，避免 macOS 夹具因缺少解释器提前进入 Unicode 折叠失败。
        for name, output in (("uname", "Linux"), ("lsattr", "---------- /ignored")):
            tool = directory / name
            tool.write_text(f'#!/bin/sh\nprintf "%s\\n" {shlex.quote(output)}\n', encoding="utf-8")
            tool.chmod(0o755)
        stat_tool = directory / "stat"
        stat_executable = shutil.which("gstat") or shutil.which("stat")
        stat_tool.write_text('#!/bin/sh\nif [ "$1" = -f ]; then printf "%s\n" ext2/ext3; exit 0; fi\n'
                             f'exec {shlex.quote(stat_executable)} "$@"\n', encoding="utf-8")
        stat_tool.chmod(0o755)
        # APFS 的实际 inode 查找也可能先命中；本夹具只测缺少 rename 工具，禁用该探测。
        # 其他 tr 调用照常执行，大小写探测本身由独立回归用例覆盖。
        tool = directory / "tr"
        tool.unlink()
        tool.write_text('#!/bin/sh\nif [ "$1" = a-zA-Z ] && [ "$2" = A-Za-z ]; then exec cat; fi\n'
                        f'exec {shlex.quote(shutil.which("tr"))} "$@"\n', encoding="utf-8")
        tool.chmod(0o755)
        tool = directory / "mv"
        tool.write_text('#!/bin/sh\nif [ "$1" = --help ]; then printf "%s\\n" "BSD mv"; exit 1; fi\nprintf unsafe > "$HOME/unsafe-mv-called"\nexit 9\n', encoding="utf-8")
        tool.chmod(0o755)
        self.env["PATH"] = str(directory)
        return directory

    def await_path(self, path, process, timeout=10):
        deadline = time.monotonic() + timeout
        while not path.exists():
            if process.poll() is not None:
                if path.exists():
                    return
                self.fail(f"进程在 {path.name} 前退出")
            self.assertLess(time.monotonic(), deadline, f"等待 {path.name} 超时")
            time.sleep(0.01)

    def await_pid(self, path, process, timeout=10):
        deadline = time.monotonic() + timeout
        while True:
            try:
                value = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                value = ""
            if re.fullmatch(r"[0-9]+\n", value):
                return int(value)
            if process.poll() is not None:
                try:
                    value = path.read_text(encoding="utf-8")
                except FileNotFoundError:
                    value = ""
                if re.fullmatch(r"[0-9]+\n", value):
                    return int(value)
                self.fail(f"进程在完整 PID 标记 {path.name} 前退出")
            self.assertLess(time.monotonic(), deadline, f"等待完整 PID 标记 {path.name} 超时")
            time.sleep(0.01)

    def perl_path(self, path):
        # 原始 UTF-8 路径由环境传入，避免把 JSON 的 Unicode 转义误当作 Perl 字符串。
        name = f"AGENTS_TEST_PATH_{self.perl_path_count}"
        self.perl_path_count += 1
        self.env[name] = str(path)
        return "$ENV{" + name + "}"

    def stop_process(self, process):
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.communicate(timeout=5)

    def start_build(self, *platforms, extra_env=None):
        process = subprocess.Popen(["bash", str(self.repo / "build.sh"), *platforms],
                                   env=dict(self.env, **(extra_env or {})), stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True, encoding="utf-8", start_new_session=True)
        self.addCleanup(self.stop_process, process)
        return process

    def release_gate(self, gate, process):
        deadline = time.monotonic() + 10
        while True:
            try:
                descriptor = os.open(gate, os.O_WRONLY | os.O_NONBLOCK)
                break
            except OSError:
                self.assertIsNone(process.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write("continue\n")

    def instrument_lock_backend(self, helper, executable, replacements=None, **hooks):
        # 只在真正的锁助手内注入边界条件；exec 保持原始构建 PID。
        perl = {
            "loop": ("          while (1) {\n", "          ", False),
            "iteration": ("          while (1) {\n", "            ", True),
            "before_open": ("            sysopen($file, $path,", "            ", False),
            "after_open": ("            my $status = state();\n", "            ", False),
            "before_flock": ("            flock($file, LOCK_EX) or die \"无法获取构建锁：$!\\n\";\n", "            ", False),
            "after_flock": ("            $status = state();\n", "            ", False),
        }
        python = {
            "loop": ("        while True:\n", "        ", False),
            "iteration": ("        while True:\n", "            ", True),
            "before_open": ("            try:\n                descriptor = os.open", "            ", False),
            "after_open": ("            status = state()\n", "            ", False),
            "before_flock": ("            fcntl.flock(descriptor, fcntl.LOCK_EX)\n", "            ", False),
            "after_flock": ("            fcntl.flock(descriptor, fcntl.LOCK_EX)\n", "            ", True),
        }
        configuration = {"executable": executable, "hooks": hooks,
                         "anchors": perl if helper == "perl" else python, "replacements": replacements or {}}
        wrapper = self.root / ("instrument-" + helper + ".py")
        wrapper.write_text('import json, os, sys\n'
                           'config = json.loads(' + repr(json.dumps(configuration, ensure_ascii=False)) + ')\n'
                           'args = sys.argv[1:]\n'
                           'if len(args) >= 3 and args[2] == "acquire":\n'
                           '    code = args[1]\n'
                           '    for old, new in config["replacements"].items():\n'
                           '        if old not in code: raise RuntimeError("缺少替换注入点")\n'
                           '        code = code.replace(old, new, 1)\n'
                           '    for phase, snippet in config["hooks"].items():\n'
                           '        anchor, indent, after = config["anchors"][phase]\n'
                           '        if anchor not in code: raise RuntimeError("缺少锁注入点：" + phase)\n'
                           '        inserted = "".join(indent + line + "\\n" for line in snippet.splitlines())\n'
                           '        code = code.replace(anchor, anchor + inserted if after else inserted + anchor, 1)\n'
                           '    args[1] = code\n'
                           'elif "_AGENTS_BUILD_LOCK_VERIFIED" in os.environ:\n'
                           '    raise RuntimeError("内部锁标记泄漏给子进程")\n'
                           'os.execv(config["executable"], [config["executable"], *args])\n', encoding="utf-8")
        self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')

    def test_clean_default_install_and_uninstall(self):
        self.deploy(env={"HOME": str(self.home), "PATH": os.environ["PATH"], "TMPDIR": str(self.tmpdir)})
        self.assertEqual(self.target.read_text(encoding="utf-8"), f"@{self.repo}/{self.default_profile}\n")
        result = subprocess.run(["/bin/sh", "-c", '. "$1"; printf "%s" "$AGENT_REPO_DIR"',
                                 "sh", str(self.codex / "agent-env.sh")], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, str(self.repo))
        self.deploy("--uninstall", "--profile", "../../unused")
        self.assertEqual(self.target.read_bytes(), b"")

    def test_profile_arrives_during_pull(self):
        (self.repo / ".git").mkdir()
        self.fake_tool("git", 'printf "# new\\n" > "$2/AGENTS-NEW.md"\n')
        self.deploy("--profile", "AGENTS-NEW.md")
        self.assertEqual(self.target.read_text(encoding="utf-8"), f"@{self.repo}/AGENTS-NEW.md\n")

    def test_real_pull_rechecks_directory_ancestors_before_mkdir(self):
        remote = self.root / "remote.git"
        env = dict(self.env, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TERMINAL_PROMPT="0", LC_ALL="C")

        def git(*args, data=None):
            result = subprocess.run(["git", *map(str, args)], input=data, env=env,
                                    capture_output=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
            return result.stdout

        git("init", "--bare", remote)
        git("-C", remote, "symbolic-ref", "HEAD", "refs/heads/main")

        def import_fixture(path, content, parent=None, mode="100644"):
            # 仅向临时 bare 夹具导入合成历史；不运行 git commit 或 git push。
            stream = ("commit refs/heads/main\n"
                      "committer Fixture <fixture@example.invalid> 1700000000 +0000\n"
                      "data 7\nfixture\n").encode("ascii")
            if parent:
                stream += b"from " + parent.strip() + b"\n"
            stream += f"M {mode} inline {path}\ndata {len(content)}\n".encode("ascii") + content + b"\n\ndone\n"
            git("-C", remote, "fast-import", "--quiet", data=stream)
            return git("-C", remote, "rev-parse", "main").strip()

        base = import_fixture("fixture-base.txt", b"base\n")
        # 每种场景先克隆更新前版本，远端新增的普通文件由真正的 pull 拉回。
        for option in ("--dev-root", "--codex-home"):
            checkout = self.root / ("checkout" + option)
            git("clone", "--quiet", remote, checkout)
            shutil.copy2(self.repo / "deploy-agents.sh", checkout / "deploy-agents.sh")
            shutil.copy2(self.repo / self.default_profile, checkout / self.default_profile)
            filename = "new-file" + option
            tip = import_fixture(filename, b"ordinary file\n", parent=base)
            old_repo = self.repo
            self.repo = checkout
            try:
                output = self.deploy(option, str(checkout / filename / "child"), env=env, ok=False)
            finally:
                self.repo = old_repo
            self.assertIn("不是目录", output)
            self.assertEqual(git("-C", checkout, "rev-parse", "HEAD").strip(), tip)
            self.assertEqual((checkout / filename).read_bytes(), b"ordinary file\n")
            self.assertFalse(self.codex.exists())
            self.assertFalse((self.home / "dev").exists())
            self.assertFalse((checkout / filename / "child").exists())
            base = tip
        # 真实 pull 改变目录链接目标，必须从原始入参重新解析，而不是沿用 dir_a。
        for option in ("--codex-home", "--dev-root"):
            linkname = "link" + option
            base = import_fixture(linkname, b"dir_a", parent=base, mode="120000")
            checkout = self.root / ("switch" + option)
            git("clone", "--quiet", remote, checkout)
            shutil.copy2(self.repo / "deploy-agents.sh", checkout / "deploy-agents.sh")
            shutil.copy2(self.repo / self.default_profile, checkout / self.default_profile)
            dir_a, dir_b = checkout / "dir_a", checkout / "dir_b"
            dir_a.mkdir()
            dir_b.mkdir()
            tip = import_fixture(linkname, b"dir_b", parent=base, mode="120000")
            codex = checkout / linkname if option == "--codex-home" else self.root / "switched-codex"
            dev = checkout / linkname if option == "--dev-root" else self.root / "switched-dev"
            old_repo = self.repo
            self.repo = checkout
            try:
                output = self.deploy("--codex-home", str(codex), "--dev-root", str(dev), env=env)
            finally:
                self.repo = old_repo
            self.assertEqual(git("-C", checkout, "rev-parse", "HEAD").strip(), tip)
            self.assertEqual((checkout / linkname).resolve(), dir_b)
            self.assertEqual(list(dir_a.iterdir()), [])
            final_codex = dir_b if option == "--codex-home" else codex
            self.assertEqual((final_codex / "AGENTS.md").read_text(encoding="utf-8"), f"@{checkout}/{self.default_profile}\n")
            self.assertIn(f"export DEV_ROOT='{dev}'", (final_codex / "agent-env.sh").read_text(encoding="utf-8"))
            self.assertIn(f"export CODEX_HOME='{codex}'", (final_codex / "agent-env.sh").read_text(encoding="utf-8"))
            self.assertIn(f"CODEX_HOME={final_codex}", output)
            home_dev = self.home / "dev"
            self.assertTrue(home_dev.is_symlink())
            self.assertEqual(os.readlink(home_dev), str(dev))
            if option == "--dev-root":
                self.assertEqual(home_dev.resolve(), dir_b)
            # 真正加载环境文件后再部署：末级链接必须仍可跟随第二次 pull 切换到 C。
            loaded = subprocess.run(
                ["/bin/sh", "-c", '. "$1"; exec "$2" -c "$3"', "sh",
                 str(final_codex / "agent-env.sh"), sys.executable,
                 "import json, os; print(json.dumps(dict(os.environ)))"],
                env=env, capture_output=True, text=True, encoding="utf-8", timeout=15)
            self.assertEqual(loaded.returncode, 0, loaded.stderr)
            loaded_env = json.loads(loaded.stdout)
            snapshot_b = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in dir_b.iterdir()}
            dir_c = checkout / "dir_c"
            dir_c.mkdir()
            tip_c = import_fixture(linkname, b"dir_c", parent=tip, mode="120000")
            self.repo = checkout
            try:
                output = self.deploy(env=loaded_env)
            finally:
                self.repo = old_repo
            self.assertEqual(git("-C", checkout, "rev-parse", "HEAD").strip(), tip_c)
            self.assertEqual((checkout / linkname).resolve(), dir_c)
            self.assertEqual(snapshot_b, {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in dir_b.iterdir()})
            final_codex_c = dir_c if option == "--codex-home" else codex
            self.assertEqual((final_codex_c / "AGENTS.md").read_text(encoding="utf-8"), f"@{checkout}/{self.default_profile}\n")
            final_dev_c = dir_c if option == "--dev-root" else dev
            self.assertIn(f"DEV_ROOT={final_dev_c}", output)
            self.assertIn(f"CODEX_HOME={final_codex_c}", output)
            self.assertNotIn("不一致", output)
            if option == "--dev-root":
                self.assertEqual(home_dev.resolve(), dir_c)
            self.assertEqual(os.readlink(home_dev), str(dev))
            home_dev.unlink()
            base = tip_c

    def test_missing_profile_and_bad_arguments(self):
        for args in (("--codex-home", "--dry-run"), ("--profile", "../outside.md"),
                     ("--profile", "missing.md", "--dry-run"), ("--profile", "missing.md", "--no-git-pull")):
            self.deploy(*args, ok=False)
            self.assertFalse(self.codex.exists())

    def test_missing_profile_rejects_unsafe_existing_ancestors_before_pull(self):
        (self.repo / ".git").mkdir()
        self.fake_tool("git", 'touch "$HOME/git-called"\n')
        outside = self.root / "outside"
        outside.mkdir()
        file = self.root / "ordinary-file"
        file.write_text("保留\n", encoding="utf-8")
        link = self.repo / "profiles"
        for destination, message in ((outside, "位于仓库外"),
                                     (file, "不是目录"), (self.root / "missing", "不是目录")):
            link.symlink_to(destination, target_is_directory=True)
            self.assertIn(message, self.deploy("--profile", "profiles/new.md", ok=False))
            self.assertFalse((self.home / "git-called").exists())
            self.assertFalse(self.codex.exists())
            self.assertFalse((self.home / "dev").exists())
            link.unlink()
        self.assertEqual(list(outside.iterdir()), [])
        self.assertEqual(file.read_text(encoding="utf-8"), "保留\n")
        sub = self.repo / "sub"
        sub.mkdir()
        (sub / "existing.md").write_text("# 仓内文件\n", encoding="utf-8")
        (outside / "b").symlink_to(sub, target_is_directory=True)
        (self.repo / "a").symlink_to(outside, target_is_directory=True)
        for name in ("new.md", "existing.md"):
            self.assertIn("位于仓库外", self.deploy("--profile", f"a/b/{name}", ok=False))
            self.assertFalse((self.home / "git-called").exists())
            self.assertFalse(self.codex.exists())

    def test_single_link_cannot_leave_repo_and_return_within_its_target(self):
        (self.repo / ".git").mkdir()
        self.fake_tool("git", 'touch "$HOME/git-called"\n')
        outside = self.root / "outside"
        outside.mkdir()
        sub = self.repo / "sub"
        sub.mkdir()
        (sub / "existing.md").write_text("# 仓内文件\n", encoding="utf-8")
        (outside / "back").symlink_to(sub, target_is_directory=True)
        link = self.repo / "a"
        for destination in ("../outside/back", str(outside / "back")):
            link.symlink_to(destination, target_is_directory=True)
            for name in ("missing.md", "existing.md"):
                with self.subTest(destination=destination, profile=name):
                    self.assertIn("位于仓库外", self.deploy("--profile", f"a/{name}", ok=False))
                    self.assertFalse((self.home / "git-called").exists())
                    self.assertFalse(self.codex.exists())
                    self.assertFalse((self.home / "dev").exists())
            link.unlink()
        real = self.repo / "real.md"
        real.write_text("# 真实文件\n", encoding="utf-8")
        (outside / "mid.md").symlink_to(real)
        leaf = self.repo / "link.md"
        for destination in ("../outside/mid.md", str(outside / "mid.md")):
            leaf.symlink_to(destination)
            self.assertIn("位于仓库外", self.deploy("--profile", "link.md", ok=False))
            self.assertFalse((self.home / "git-called").exists())
            self.assertFalse(self.codex.exists())
            leaf.unlink()

    def test_profile_link_dotdot_escape_rejected_before_pull(self):
        (self.repo / ".git").mkdir()
        self.fake_tool("git", 'touch "$HOME/git-called"\n')
        outside = self.root / "outside"
        (outside / "sub").mkdir(parents=True)
        (outside / "escape.md").write_text("# 外部内容\n", encoding="utf-8")
        (self.repo / "sublink").symlink_to(outside / "sub", target_is_directory=True)
        self.assertFalse((self.repo / "escape.md").exists())
        self.assertIn("位于仓库外", self.deploy("--profile", "sublink/../escape.md", ok=False))
        self.assertFalse((self.home / "git-called").exists())
        self.assertFalse(self.codex.exists())

    def test_profile_file_link_keeps_selected_import_and_rejects_escape(self):
        v1, v2 = self.repo / "v1.md", self.repo / "v2.md"
        v1.write_text("# 第一版\n", encoding="utf-8")
        v2.write_text("# 第二版\n", encoding="utf-8")
        current = self.repo / "current.md"
        current.symlink_to(v1.name)
        output = self.deploy("--profile", "current.md")
        expected = f"@{current}\n".encode("utf-8")
        self.assertEqual(self.target.read_bytes(), expected)
        self.assertIn(f"已引入配置：@{current}", output)
        current.unlink()
        current.symlink_to(v2.name)
        v1.unlink()
        self.assertEqual(Path(self.target.read_text(encoding="utf-8").strip()[1:]).resolve(strict=True), v2)
        self.deploy("--profile", "current.md")
        self.assertEqual(self.target.read_bytes(), expected)
        # 仓内目录链接可用，但引入行父目录必须物理化且仍在仓内。
        sub = self.repo / "sub"
        sub.mkdir()
        (sub / "current.md").symlink_to(v2)
        (self.repo / "sub-link").symlink_to(sub, target_is_directory=True)
        self.deploy("--profile", "sub-link/current.md")
        selected = f"@{sub}/current.md\n".encode("utf-8")
        self.assertEqual(self.target.read_bytes(), selected)
        outside = self.root / "outside"
        outside.mkdir()
        outside_file = outside / "outside.md"
        outside_file.write_text("# 外部\n", encoding="utf-8")
        current.unlink()
        current.symlink_to(outside_file)
        self.deploy("--profile", "current.md", ok=False)
        self.assertEqual(self.target.read_bytes(), selected)
        # 最终文件即使回到仓内，选中路径的物理父目录也不能越界。
        (outside / "back.md").symlink_to(v2)
        (self.repo / "outside-link").symlink_to(outside, target_is_directory=True)
        self.assertIn("位于仓库外", self.deploy("--profile", "outside-link/back.md", ok=False))
        self.assertEqual(self.target.read_bytes(), selected)

    def test_post_pull_profile_must_be_safe(self):
        (self.repo / ".git").mkdir()
        outside = self.root / "outside.md"
        outside.write_text("# outside\n", encoding="utf-8")
        self.fake_tool("git", f'ln -s "{outside}" "$2/AGENTS-NEW.md"\n')
        self.deploy("--profile", "AGENTS-NEW.md", ok=False)
        self.assertFalse(self.codex.exists())
        self.assertFalse((self.home / "dev").exists())

    def test_external_and_broken_links(self):
        self.codex.mkdir()
        outside = self.root / "outside"
        outside.write_text("private", encoding="utf-8")
        (self.repo / ".git").mkdir()
        self.fake_tool("git", 'touch "$HOME/git-called"\n')
        for source in (outside, self.root / "missing"):
            self.target.symlink_to(source)
            self.deploy(ok=False)
            self.assertFalse((self.home / "git-called").exists())
            self.assertFalse((self.home / "dev").exists())
            message = self.deploy("--uninstall", "--profile", "missing.md")
            self.assertIn("卸载未改动链接", message)
            self.assertTrue(self.target.is_symlink())
            self.target.unlink()
        self.assertEqual(outside.read_text(encoding="utf-8"), "private")

    def test_internal_link_and_migration_rollback(self):
        self.codex.mkdir()
        self.target.symlink_to(os.path.relpath(self.repo / "AGENTS-LINUX.md", self.codex))
        self.deploy("--dry-run")
        self.assertTrue(self.target.is_symlink())
        # 只让最终 AGENTS 原子移动失败，并检查正式链接在发布时仍存在。
        self.fake_atomic_mv(before='case "$2" in */.AGENTS.md.*) test -L "$3" || touch "$HOME/link-gap"; exit 9 ;; esac\n')
        self.deploy(ok=False)
        self.assertTrue(self.target.is_symlink())
        self.assertFalse(list(self.codex.glob("AGENTS.md.bak-*")))
        self.assertFalse((self.home / "link-gap").exists())
        self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))
        self.fake_atomic_mv()
        original = (self.repo / "AGENTS-LINUX.md").read_bytes()
        self.deploy()
        self.assertFalse(self.target.is_symlink())
        self.assertEqual(len(list(self.codex.glob("AGENTS.md.bak-*"))), 1)
        self.assertEqual((self.repo / "AGENTS-LINUX.md").read_bytes(), original)

    def test_deploy_atomic_replace_without_safe_helpers_fails_closed(self):
        self.codex.mkdir()
        self.restricted_rename_path()
        source = self.repo / "AGENTS-LINUX.md"
        original_source = source.read_bytes()
        for kind in ("regular", "internal-link", "directory", "environment"):
            with self.subTest(kind=kind):
                if kind == "internal-link":
                    self.target.symlink_to(source)
                elif kind == "directory":
                    self.target.mkdir()
                else:
                    self.target.write_bytes(b"original agents\n")
                options = ["--no-git-pull", "--no-dev-link"]
                if kind == "environment":
                    (self.codex / "agent-env.sh").write_bytes(b"original env\n")
                else:
                    options.append("--no-env-file")
                output = self.deploy(*options, ok=False)
                if kind == "directory":
                    self.assertEqual(list(self.target.iterdir()), [])
                    self.target.rmdir()
                else:
                    self.assertIn("需要 Perl 或 Python 3", output)
                    if kind == "internal-link":
                        self.assertTrue(self.target.is_symlink())
                    else:
                        self.assertEqual(self.target.read_bytes(), b"original agents\n")
                    self.target.unlink()
                if kind == "environment":
                    self.assertEqual((self.codex / "agent-env.sh").read_bytes(), b"original env\n")
                self.assertEqual(source.read_bytes(), original_source)
                self.assertFalse((self.home / "unsafe-mv-called").exists())
                self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))
                self.assertFalse(list(self.codex.glob(".agent-env.sh.*")))
                self.assertFalse(list(self.codex.glob("*.bak-*")))

    def test_link_backup_cleanup_before_replace_and_on_signals(self):
        script = self.repo / "deploy-agents.sh"
        original_script = script.read_text(encoding="utf-8")
        source = self.repo / "AGENTS-LINUX.md"
        original_source = source.read_bytes()
        for fault in ("directory", "TERM", "INT"):
            with self.subTest(fault=fault):
                codex = self.root / ("backup-" + fault)
                codex.mkdir()
                target = codex / "AGENTS.md"
                target.symlink_to(source)
                marker = self.root / ("copied-" + fault)
                action = 'rm "$AGENTS_TARGET" && mkdir "$AGENTS_TARGET"' if fault == "directory" else f'kill -{fault} "$$"'
                script.write_text(original_script.replace('  backup="$BACKUP_TMP"',
                                  '  backup="$BACKUP_TMP"\n  printf copied > ' + shlex.quote(str(marker)) + '; ' + action, 1), encoding="utf-8")
                output = self.deploy("--no-git-pull", "--no-dev-link", "--no-env-file", "--codex-home", str(codex), ok=False)
                self.assertTrue(marker.exists())
                if fault == "directory":
                    self.assertTrue(target.is_dir())
                    self.assertEqual(list(target.iterdir()), [])
                else:
                    self.assertTrue(target.is_symlink())
                self.assertEqual(source.read_bytes(), original_source)
                self.assertFalse(list(codex.glob("AGENTS.md.bak-*")))
                self.assertFalse(list(codex.glob(".AGENTS.md.*")))

        script.write_text(original_script, encoding="utf-8")

    def test_link_migration_records_result_before_deferred_signal_exit(self):
        source = self.repo / "AGENTS-LINUX.md"
        original_source = source.read_bytes()
        for signal_name, exit_code in (("TERM", 143), ("INT", 130)):
            for success in (True, False):
                with self.subTest(signal=signal_name, success=success):
                    codex = self.root / f"migration-{signal_name}-{success}"
                    codex.mkdir()
                    target = codex / "AGENTS.md"
                    target.symlink_to(source)
                    action = f'kill -{signal_name} "$PPID"\n'
                    if success:
                        self.fake_atomic_mv(after=action)
                    else:
                        self.fake_atomic_mv(before=action + 'exit 9\n')
                    result = subprocess.run(["bash", str(self.repo / "deploy-agents.sh"),
                                             "--no-git-pull", "--no-dev-link", "--no-env-file",
                                             "--codex-home", str(codex), "--profile", "AGENTS-LINUX.md"],
                                            env=self.env, capture_output=True, timeout=15)
                    self.assertEqual(result.returncode, exit_code, result.stderr)
                    backups = list(codex.glob("AGENTS.md.bak-*"))
                    if success:
                        self.assertTrue(target.is_file())
                        self.assertFalse(target.is_symlink())
                        self.assertEqual(target.read_bytes(), f"@{source}\n".encode("utf-8"))
                        self.assertIn("已更新".encode("utf-8"), result.stdout)
                        self.assertEqual(len(backups), 1)
                        self.assertTrue(backups[0].is_symlink())
                        self.assertEqual(os.readlink(backups[0]), str(source))
                    else:
                        self.assertTrue(target.is_symlink())
                        self.assertEqual(backups, [])
                        self.assertNotIn("已更新".encode("utf-8"), result.stdout)
                    self.assertEqual(source.read_bytes(), original_source)
                    self.assertFalse(list(codex.glob(".AGENTS.md.*")))

    def test_completed_rename_then_child_term_preserves_migration_backup(self):
        source = self.repo / "AGENTS-LINUX.md"
        original = source.read_bytes()
        for group in (False, True):
            with self.subTest(process_group=group):
                codex = self.root / ("child-term-" + str(group))
                codex.mkdir()
                target = codex / "AGENTS.md"
                target.symlink_to(source)
                self.fake_atomic_mv(after='kill -TERM 0\n' if group else 'kill -TERM "$$"\n')
                result = subprocess.run(["bash", str(self.repo / "deploy-agents.sh"), "--no-git-pull",
                                         "--no-dev-link", "--no-env-file", "--codex-home", str(codex),
                                         "--profile", "AGENTS-LINUX.md"], env=self.env, capture_output=True,
                                        timeout=15, start_new_session=True)
                self.assertEqual(result.returncode, 143, result.stderr)
                self.assertFalse(target.is_symlink())
                self.assertEqual(target.read_bytes(), f"@{source}\n".encode("utf-8"))
                self.assertIn("已更新".encode("utf-8"), result.stdout)
                backups = list(codex.glob("AGENTS.md.bak-*"))
                self.assertEqual(len(backups), 1)
                self.assertTrue(backups[0].is_symlink())
                self.assertEqual(os.readlink(backups[0]), str(source))
                self.assertEqual(source.read_bytes(), original)
                self.assertFalse(list(codex.glob(".AGENTS.md.*")))

    def test_readonly_bom_idempotence(self):
        self.codex.mkdir()
        for mode in (0o444, 0o400):
            if self.target.exists():
                self.target.chmod(0o600)
            self.target.write_text(f"\ufeff@{self.repo}/old.md\n@/other/keep.md\n保留\n", encoding="utf-8")
            self.target.chmod(mode)
            self.deploy()
            self.assertEqual(self.target.stat().st_mode & 0o777, mode)
            self.assertEqual(self.target.read_text(encoding="utf-8"), f"@{self.repo}/{self.default_profile}\n@/other/keep.md\n保留\n")
            before = self.target.stat().st_mtime_ns
            self.deploy()
            self.assertEqual(self.target.stat().st_mtime_ns, before)

    def test_env_link_and_posix_quotes(self):
        self.codex.mkdir()
        external = self.root / "external"
        external.write_text("private", encoding="utf-8")
        envfile = self.codex / "agent-env.sh"
        envfile.symlink_to(external)
        self.deploy(ok=False)
        self.assertTrue(envfile.is_symlink())
        self.assertEqual(external.read_text(encoding="utf-8"), "private")
        envfile.unlink()
        dev = self.root / "中文 空格'目录"
        self.deploy("--dev-root", str(dev))
        result = subprocess.run(["/bin/sh", "-c", '. "$1"; printf "%s" "$DEV_ROOT"', "sh", str(envfile)],
                                capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, str(dev))

    def test_physical_path_then_dotdot(self):
        actual = self.root / "actual"
        (actual / "child").mkdir(parents=True)
        (self.home / "link").symlink_to(actual / "child", target_is_directory=True)
        self.deploy("--dev-root", str(self.home / "link/../dev"), "--no-dev-link")
        content = (self.codex / "agent-env.sh").read_text(encoding="utf-8")
        self.assertIn(str(actual / "dev"), content)
        self.assertTrue((actual / "dev").is_dir())
        message = self.deploy("--dev-root", "./dev", "--dry-run", cwd=self.home)
        self.assertNotIn("开发目录软链接", message)

    def test_cr_lf_paths_rejected_before_any_side_effect(self):
        for name in ("AGENT_REPO_DIR", "AGENTS_PROFILE", "CODEX_HOME", "DEV_ROOT", "HOME"):
            for char in ("\n", "\r"):
                env = dict(self.env, **{name: str(self.root / "bad") + char + "suffix"})
                self.assertIn("不允许包含", self.deploy(env=env, ok=False))
                self.assertFalse(self.codex.exists())
                self.assertFalse((self.root / "bad").exists())
        for option in ("--repo-dir", "--profile", "--codex-home", "--dev-root"):
            for char in ("\n", "\r"):
                self.deploy(option, str(self.root / "bad") + char + "suffix", ok=False)
                self.assertFalse(self.codex.exists())

    def test_no_env_file_ignores_env_directory(self):
        self.codex.mkdir()
        envfile = self.codex / "agent-env.sh"
        envfile.mkdir()
        self.deploy("--no-env-file")
        self.assertTrue(self.target.is_file())
        self.assertTrue(envfile.is_dir())
        self.assertEqual(list(envfile.iterdir()), [])

    def test_dev_root_cannot_occupy_deployment_files(self):
        (self.repo / ".git").mkdir()
        self.fake_tool("git", 'touch "$HOME/git-called"\n')
        alias = self.root / "home-alias"
        alias.symlink_to(self.home, target_is_directory=True)
        for name in ("AGENTS.md", "agent-env.sh"):
            for dev_root in (self.codex / name, self.codex / name / "child", alias / ".codex" / name):
                self.assertIn("路径冲突", self.deploy("--dev-root", str(dev_root), ok=False))
                self.assertFalse(self.codex.exists())
                self.assertFalse((self.home / "git-called").exists())
        # HOME_DEV 也不能成为配置文件的子目录。
        env = dict(self.env, HOME=str(self.codex / "AGENTS.md"))
        self.assertIn("路径冲突", self.deploy("--codex-home", str(self.codex), "--dev-root", str(self.root / "dev"), env=env, ok=False))
        self.assertFalse(self.codex.exists())
        # 关闭环境文件写入时，该路径仍可作为开发目录使用。
        self.deploy("--no-env-file", "--no-git-pull", "--dev-root", str(self.codex / "agent-env.sh"))
        self.assertTrue(self.target.is_file())
        self.assertTrue((self.codex / "agent-env.sh").is_dir())

    def test_darwin_case_insensitive_directory_conflicts(self):
        (self.repo / ".git").mkdir()
        self.fake_tool("git", 'touch "$HOME/git-called"\n')
        self.fake_tool("uname", "printf '%s\\n' Darwin\n")
        self.env["LC_ALL"] = "C"
        apfs = self.root / "apfs"
        apfs.mkdir()
        codex = apfs / "cfg"
        self.env["CODEX_HOME"] = str(codex)
        self.fake_tool("diskutil", "printf '%s\\n' 'File System Personality: APFS'\n")
        for name in ("AGENT-ENV.SH", "agents.md"):
            for dev_root in (codex / name, codex / name / "child"):
                self.assertIn("路径冲突", self.deploy("--dev-root", str(dev_root), ok=False))
                self.assertFalse(codex.exists())
                self.assertFalse((self.home / "git-called").exists())
        # HOME_DEV 同样使用大小写不敏感比较。
        env = dict(self.env, HOME=str(codex / "agents.md"))
        self.assertIn("路径冲突", self.deploy("--codex-home", str(codex), "--dev-root", str(self.root / "dev"), env=env, ok=False))
        # 关闭环境文件写入时仍允许该路径；Linux 对两个文件名均保留大小写敏感行为。
        self.deploy("--dry-run", "--no-env-file", "--dev-root", str(codex / "AGENT-ENV.SH"))
        self.fake_tool("uname", "printf '%s\\n' Linux\n")
        for name in ("AGENT-ENV.SH", "agents.md"):
            self.deploy("--dry-run", "--dev-root", str(codex / name))
        self.assertFalse(codex.exists())

    def test_darwin_unicode_casefold_and_fallback(self):
        (self.repo / ".git").mkdir()
        self.fake_tool("git", 'touch "$HOME/git-called"\n')
        self.fake_tool("uname", "printf '%s\\n' Darwin\n")
        self.env["LC_ALL"] = "C"
        apfs = self.root / "apfs"
        apfs.mkdir()
        self.fake_tool("diskutil", "printf '%s\\n' 'File System Personality: APFS'\n")
        upper = apfs / "Équipe"
        lower = apfs / "équipe"
        for fallback in (False, True):
            if fallback:
                self.fake_tool("perl", "exit 2\n")
                self.fake_tool("python3", f'exec {shlex.quote(sys.executable)} "$@"\n')
            for codex_home, dev_parent in ((upper, lower), (apfs / "Café", apfs / "Cafe\u0301")):
                message = self.deploy("--codex-home", str(codex_home), "--dev-root", str(dev_parent / "agents.md"), ok=False)
                self.assertIn("路径冲突", message)
                self.assertFalse(codex_home.exists())
                self.assertFalse(dev_parent.exists())
                self.assertFalse((self.home / "git-called").exists())
        # 两种 Unicode 折叠工具都失败时，禁止退化为 ASCII 比较后继续部署。
        self.fake_tool("python3", "exit 2\n")
        message = self.deploy("--codex-home", str(upper), "--dev-root", str(lower / "agents.md"), ok=False)
        self.assertIn("Unicode", message)
        self.assertFalse(upper.exists())
        self.assertFalse((self.home / "git-called").exists())

    def test_directory_inputs_require_directory_ancestors(self):
        (self.repo / ".git").mkdir()
        self.fake_tool("git", 'touch "$HOME/git-called"\n')
        file = self.root / "ordinary-file"
        file.write_text("保留", encoding="utf-8")
        alias = self.root / "file-link"
        alias.symlink_to(file)
        broken = self.root / "broken-link"
        broken.symlink_to(self.root / "missing")
        for option in ("--dev-root", "--codex-home"):
            for path in (file, alias, broken, file / "child", alias / "child", file / ".." / "new-dir"):
                for preview in (False, True):
                    args = [option, str(path)] + (["--dry-run"] if preview else [])
                    self.assertIn("不是目录", self.deploy(*args, ok=False))
                    self.assertFalse(self.codex.exists())
                    self.assertFalse((self.home / "git-called").exists())
                    self.assertEqual(file.read_text(encoding="utf-8"), "保留")
        self.assertFalse((self.root / "new-dir").exists())

    def test_darwin_case_sensitive_apfs_allows_case_variants(self):
        apfs = self.root / "apfs"
        apfs.mkdir()
        codex = apfs / "cfg"
        self.fake_tool("uname", "printf '%s\\n' Darwin\n")
        self.fake_tool("diskutil", "printf '%s\\n' 'File System Personality: Case-sensitive APFS'\n")
        self.env["LC_ALL"] = "C"
        for name in ("agents.md", "AGENT-ENV.SH"):
            self.deploy("--dry-run", "--codex-home", str(codex), "--dev-root", str(codex / name))
        self.assertEqual(list(apfs.iterdir()), [])

    def test_linux_case_insensitive_mount_and_casefold_attribute(self):
        (self.repo / ".git").mkdir()
        self.fake_tool("git", 'touch "$HOME/git-called"\n')
        self.fake_tool("uname", "printf '%s\\n' Linux\n")
        for kind in ("vfat", "casefold"):
            mount = self.root / kind
            mount.mkdir()
            codex = mount / "cfg"
            self.fake_tool("stat", "printf '%s\\n' " + ("vfat" if kind == "vfat" else "ext2/ext3") + "\n")
            self.fake_tool("lsattr", "printf '%s\\n' '------F--- /ignored'\n" if kind == "casefold" else "exit 1\n")
            for name in ("agents.md", "AGENT-ENV.SH"):
                self.assertIn("路径冲突", self.deploy("--codex-home", str(codex), "--dev-root", str(codex / name), ok=False))
                self.assertFalse(codex.exists())
                self.assertFalse((self.home / "git-called").exists())

    def test_case_sensitive_hardlinks_do_not_imply_case_insensitive_lookup(self):
        mount = self.root / "hardlinks"
        mount.mkdir()
        marker, flipped = mount / "marker", mount / "MARKER"
        marker.write_text("probe", encoding="utf-8")
        if flipped.exists():
            self.skipTest("该卷不能创建大小写不同的两个目录项")
        os.link(marker, flipped)
        self.assertEqual({p.name for p in mount.iterdir()}, {"marker", "MARKER"})
        self.assertTrue(os.path.samefile(marker, flipped))
        # 实际枚举的敏感性证据优先于文件系统类型回退结果。
        self.fake_tool("uname", "printf '%s\\n' Linux\n")
        self.fake_tool("stat", "printf '%s\\n' vfat\n")
        codex = mount / "cfg"
        for name in ("agents.md", "AGENT-ENV.SH"):
            self.deploy("--dry-run", "--codex-home", str(codex), "--dev-root", str(codex / name))
        self.assertFalse(codex.exists())

    def test_atomic_replace_rejects_directory_created_at_the_final_rename(self):
        for target_name in ("AGENTS.md", "agent-env.sh"):
            with self.subTest(target=target_name):
                codex = self.root / ("race-" + target_name)
                destination = codex / target_name
                self.fake_atomic_mv(before=f'if [ "$3" = {shlex.quote(str(destination))} ]; then mkdir "$3" || exit $?; fi\n')
                options = ["--no-git-pull", "--no-dev-link", "--codex-home", str(codex)]
                if target_name == "AGENTS.md":
                    options.append("--no-env-file")
                output = self.deploy(*options, ok=False)
                self.assertIn("原子替换失败", output)
                self.assertNotIn("已更新", output)
                self.assertNotIn("已写入环境变量文件", output)
                self.assertTrue(destination.is_dir())
                self.assertEqual(list(destination.iterdir()), [])
                self.assertFalse(list(codex.glob(".AGENTS.md.*")))
                self.assertFalse(list(codex.glob(".agent-env.sh.*")))
                self.assertFalse(list(codex.glob("*.bak-*")))

    def test_uninstall_ignores_unrelated_env_directory(self):
        env_directory = self.codex / "agent-env.sh"
        self.deploy("--no-git-pull", "--no-env-file", "--dev-root", str(env_directory))
        self.assertTrue(env_directory.is_dir())
        marker = env_directory / "keep"
        marker.write_bytes(b"preserve")
        original = self.target.read_bytes()
        self.deploy("--uninstall", "--dry-run")
        self.assertEqual(self.target.read_bytes(), original)
        self.deploy("--uninstall")
        self.assertEqual(self.target.read_bytes(), b"")
        self.assertTrue(env_directory.is_dir())
        self.assertEqual(marker.read_bytes(), b"preserve")

    def test_directory_target_created_during_deploy_never_receives_temp_file(self):
        real = {name: shlex.quote(shutil.which(name)) for name in ("mkdir", "cat", "sed")}
        hooks = (
            ("mkdir", f'{real["mkdir"]} "$@" || exit $?\n{real["mkdir"]} -p "$CODEX_HOME/AGENTS.md"\n', "AGENTS.md"),
            ("awk", f'{shlex.quote(shutil.which("awk"))} "$@" || exit $?\n{real["mkdir"]} -p "$CODEX_HOME/AGENTS.md"\n', "AGENTS.md"),
            ("sed", f'{real["sed"]} "$@" || exit $?\n{real["mkdir"]} -p "$CODEX_HOME/agent-env.sh"\n', "agent-env.sh"),
        )
        for tool, body, target_name in hooks:
            for name in real:
                (self.root / "bin" / name).unlink(missing_ok=True)
            self.fake_tool(tool, body)
            codex = self.root / ("codex-" + tool)
            output = self.deploy("--no-dev-link", env=dict(self.env, CODEX_HOME=str(codex)), ok=False)
            self.assertIn("目录", output)
            self.assertNotIn("已更新：", output)
            self.assertTrue((codex / target_name).is_dir())
            self.assertEqual(list((codex / target_name).iterdir()), [])
            self.assertFalse(list(codex.glob(".AGENTS.md.*")))
            self.assertFalse(list(codex.glob(".agent-env.sh.*")))

    def test_env_quote_failure_preserves_existing_files(self):
        self.codex.mkdir()
        self.target.write_text("保留配置\n", encoding="utf-8")
        envfile = self.codex / "agent-env.sh"
        envfile.write_text("# 保留环境\n", encoding="utf-8")
        self.fake_tool("sed", "exit 2\n")
        self.assertIn("转义失败", self.deploy(ok=False))
        self.assertEqual(self.target.read_text(encoding="utf-8"), "保留配置\n")
        self.assertEqual(envfile.read_text(encoding="utf-8"), "# 保留环境\n")
        self.assertFalse(list(self.codex.glob(".agent-env.sh.*")))

    def test_tmpdir_cr_lf_rejected_before_side_effects(self):
        (self.repo / ".git").mkdir()
        self.fake_tool("git", 'touch "$HOME/git-called"\n')
        for ending in ("\n", "\r", "middle\nname"):
            tmpdir = str(self.root / "tmp") + ending
            self.assertIn("TMPDIR 不允许包含", self.deploy(env=dict(self.env, TMPDIR=tmpdir), ok=False))
            self.assertIn("TMPDIR 不允许包含", self.build(ok=False, extra_env={"TMPDIR": tmpdir}))
            self.assertFalse(self.codex.exists())
            self.assertFalse((self.home / "git-called").exists())
            self.assertFalse(Path(tmpdir).exists())

    def test_resolved_paths_with_cr_lf_are_rejected(self):
        (self.repo / ".git").mkdir()
        self.fake_tool("git", 'touch "$HOME/git-called"\n')
        for ending in ("\n", "\r", "\n\n", "mid\nname"):
            actual = self.repo / ("profile.md" + ending)
            actual.write_text("# 有效配置\n", encoding="utf-8")
            link = self.repo / "AGENTS-LINK.md"
            link.symlink_to(actual.name)
            self.deploy("--profile", link.name, ok=False)
            self.assertFalse(self.codex.exists())
            self.assertFalse((self.home / "git-called").exists())
            link.unlink()
            directory = self.root / ("directory" + ending)
            directory.mkdir()
            alias = self.root / "alias"
            alias.symlink_to(directory, target_is_directory=True)
            for name in ("AGENT_REPO_DIR", "CODEX_HOME", "DEV_ROOT", "HOME"):
                self.deploy(env=dict(self.env, **{name: str(alias)}), ok=False)
                self.assertFalse(self.codex.exists())
                self.assertEqual(list(directory.iterdir()), [])
            alias.unlink()
        actual_dev = self.root / "dev-tail\n"
        actual_dev.mkdir()
        (self.home / "dev").symlink_to(actual_dev, target_is_directory=True)
        self.deploy("--dev-root", str(self.root / "new-dev"), ok=False)
        self.assertFalse((self.root / "new-dev").exists())
        self.assertFalse((self.home / "git-called").exists())

    def test_script_or_working_directory_with_lf_rejected(self):
        directory = self.root / "directory-tail\n"
        directory.mkdir()
        script = directory / "deploy-agents.sh"
        shutil.copy2(self.repo / "deploy-agents.sh", script)
        result = subprocess.run(["bash", str(script)], env=self.env, capture_output=True, timeout=15)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("不允许包含".encode(), result.stderr)
        self.deploy(cwd=directory, ok=False)
        self.assertFalse(self.codex.exists())

    def test_uninstall_preserves_retained_final_line_and_reports_read_errors(self):
        self.codex.mkdir()
        cases = (
            (f"@{self.repo}/old.md\n保留".encode(), "保留".encode()),
            (f"保留\n@{self.repo}/old.md".encode(), "保留\n".encode()),
            (f"@{self.repo}/old.md".encode(), b""),
        )
        for content, expected in cases:
            self.target.write_bytes(content)
            self.deploy("--uninstall")
            self.assertEqual(self.target.read_bytes(), expected)
        self.target.write_text("private", encoding="utf-8")
        self.target.chmod(0)
        try:
            if os.geteuid() != 0:
                self.assertIn("不可读", self.deploy("--uninstall", ok=False))
        finally:
            self.target.chmod(0o600)
        # 模拟 awk 读错误，不能把失败误报成“无匹配”。
        self.fake_tool("awk", "exit 2\n")
        self.assertIn("读取卸载目标失败", self.deploy("--uninstall", ok=False))
        self.assertEqual(self.target.read_text(encoding="utf-8"), "private")

    def test_uninstall_without_match_preserves_exact_bytes(self):
        self.codex.mkdir()
        for content in (b"\xef\xbb\xbf@/other/AGENTS.md", b"no newline", b"\xef\xbb\xbf", b"line\r\n"):
            self.target.write_bytes(content)
            before = self.target.stat().st_mtime_ns
            self.assertIn("原文件保持不变", self.deploy("--uninstall"))
            self.assertEqual(self.target.read_bytes(), content)
            self.assertEqual(self.target.stat().st_mtime_ns, before)

    def test_uninstall_retained_first_line_keeps_bom_bytes(self):
        self.codex.mkdir()
        self.target.write_bytes(b"\xef\xbb\xbfkeep\r\n@" + str(self.repo).encode("utf-8") + b"/AGENTS-LINUX.md\r\n")
        self.deploy("--uninstall")
        self.assertEqual(self.target.read_bytes(), b"\xef\xbb\xbfkeep\r\n")

    def test_readme_manual_unix_install_is_safe(self):
        text = (REPO / "README.md").read_text(encoding="utf-8").split("## 手动安装方式", 1)[1]
        first = text.split("```bash\n", 1)[1].split("```", 1)[0]
        existing = text.split("```bash\n", 2)[2].split("```", 1)[0]

        def manual(code, ok, tty=False):
            master = slave = None
            try:
                if tty:
                    master, slave = pty.openpty()
                    # 不发送任何输入；mv 若提示确认，测试会超时而失败。
                    code = '[ -t 0 ] || exit 99; ' + code
                with subprocess.Popen(["bash", "-c", code], env=self.env, stdin=slave if tty else subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True) as process:
                    try:
                        _, stderr = process.communicate(timeout=15)
                    except subprocess.TimeoutExpired:
                        # 连同可能等待 stdin 的 mv 子进程一起终止，保证回归测试本身有界退出。
                        os.killpg(process.pid, signal.SIGKILL)
                        process.communicate()
                        self.fail("手动安装示例等待 TTY 输入超时")
                    self.assertEqual(process.returncode == 0, ok, stderr)
            finally:
                if slave is not None:
                    os.close(slave)
                    os.close(master)

        manual(first, False)  # cd 失败不能创建或截断目标。
        self.assertFalse(self.codex.exists())
        (self.home / "mmm-agents").symlink_to(self.repo, target_is_directory=True)
        manual(first, True)
        original = self.target.read_bytes()
        manual(first, False)
        self.assertEqual(self.target.read_bytes(), original)
        self.target.unlink()
        outside = self.root / "missing"
        self.target.symlink_to(outside)
        manual(first, False)
        manual(existing, False)
        self.assertTrue(self.target.is_symlink())
        self.assertFalse(outside.exists())
        self.target.unlink()
        self.target.write_text("保留", encoding="utf-8")
        self.target.chmod(0o444)
        manual(existing, True, tty=True)
        self.assertTrue(self.target.read_text(encoding="utf-8").endswith("保留"))
        self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))
        # 类型检查和内容读取都已通过，最终 rename 前目标才变为目录。
        self.fake_atomic_mv(before='rm -f "$3" && mkdir "$3" || exit $?\n')
        manual(existing, False, tty=True)
        self.assertTrue(self.target.is_dir())
        self.assertEqual(list(self.target.iterdir()), [])
        self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))
        # mktemp 期间切换为无写端 FIFO，安全描述符必须立即拒绝。
        self.target.rmdir()
        self.target.write_bytes(b"keep\n")
        mktemp = shlex.quote(shutil.which("mktemp"))
        marker = self.root / "manual-fifo-switched"
        self.fake_tool("mktemp", f'created="$({mktemp} "$@")" || exit $?\n'
                       f'if [ ! -e {shlex.quote(str(marker))} ]; then '
                       f'rm -f {shlex.quote(str(self.target))}; '
                       f'{shlex.quote(shutil.which("mkfifo"))} {shlex.quote(str(self.target))}; '
                       f'printf changed > {shlex.quote(str(marker))}; fi\nprintf "%s\\n" "$created"\n')
        manual(existing, False, tty=True)
        self.assertTrue(stat.S_ISFIFO(self.target.lstat().st_mode))
        self.assertFalse(list(self.codex.glob(".AGENTS.*")))

    def test_special_targets_rejected_before_pull(self):
        self.codex.mkdir()
        (self.repo / ".git").mkdir()
        self.fake_tool("git", 'touch "$HOME/git-called"\n')
        for path in (self.target, self.codex / "agent-env.sh"):
            for kind in ("directory", "fifo"):
                if kind == "directory":
                    path.mkdir()
                else:
                    os.mkfifo(path)
                self.deploy(ok=False)
                self.assertFalse((self.home / "git-called").exists())
                self.assertFalse((self.home / "dev").exists())
                path.rmdir() if kind == "directory" else path.unlink()

    def test_build_writers_wait_for_rollback_before_checking_unchanged(self):
        self.build()
        first = self.repo / "AGENTS-LINUX.md"
        original = first.read_bytes()
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n并发写锁测试。\n", encoding="utf-8")
        ready, queued, gate = (self.root / name for name in ("ready", "queued", "gate"))
        os.mkfifo(gate)
        self.fake_atomic_mv(before='if [ "${BUILD_TEST_ROLE:-}" = A ]; then case "$2" in */.AGENTS-MAC.*) exit 9 ;; esac; fi\n',
                            after='if [ "${BUILD_TEST_ROLE:-}" = A ]; then case "$2" in */.AGENTS-LINUX.*) '
                            f'printf ready > {shlex.quote(str(ready))}; IFS= read -r answer < {shlex.quote(str(gate))} ;; esac; fi\n')
        helper = "perl" if shutil.which("perl") else "python3"
        executable = shutil.which(helper)
        self.fake_tool(helper, 'if [ "${BUILD_TEST_ROLE:-}" = B ] && [ "$3" = acquire ]; then '
                       f'printf queued > {shlex.quote(str(queued))}; fi\nexec {shlex.quote(executable)} "$@"\n')
        processes = []

        def await_marker(path, process):
            deadline = time.monotonic() + 10
            while not path.exists():
                self.assertIsNone(process.poll(), f"进程在 {path.name} 前退出")
                self.assertLess(time.monotonic(), deadline, f"等待 {path.name} 超时")
                time.sleep(0.01)

        def start(role, *platforms):
            tmpdir = self.root / ("tmp-" + role)
            tmpdir.mkdir()
            process = subprocess.Popen(["bash", str(self.repo / "build.sh"), *platforms],
                                       env=dict(self.env, BUILD_TEST_ROLE=role, TMPDIR=str(tmpdir)),
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                       encoding="utf-8", start_new_session=True)
            processes.append(process)
            return process

        try:
            first_process = start("A", "linux", "mac")
            await_marker(ready, first_process)
            expected = first.read_bytes()
            self.assertNotEqual(expected, original)
            second_process = start("B", "linux")
            await_marker(queued, second_process)
            with self.assertRaises(subprocess.TimeoutExpired):
                second_process.wait(timeout=0.25)
            deadline = time.monotonic() + 10
            while True:
                try:
                    descriptor = os.open(gate, os.O_WRONLY | os.O_NONBLOCK)
                    break
                except OSError:
                    self.assertIsNone(first_process.poll())
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.01)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write("continue\n")
            stdout_a, stderr_a = first_process.communicate(timeout=15)
            stdout_b, stderr_b = second_process.communicate(timeout=15)
            self.assertNotEqual(first_process.returncode, 0, stdout_a + stderr_a)
            self.assertIn("发布失败", stderr_a)
            self.assertNotIn("回滚失败", stderr_a)
            self.assertEqual(second_process.returncode, 0, stdout_b + stderr_b)
            self.assertIn("已生成：AGENTS-LINUX.md", stdout_b)
            self.assertNotIn("无变化", stdout_b)
            self.assertEqual(first.read_bytes(), expected)
            self.assertFalse(list(self.repo.glob(".AGENTS-*")))
        finally:
            for process in processes:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                try:
                    process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.communicate(timeout=5)

    def test_build_lock_wait_responds_to_parent_only_signals(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        lock, ready = self.repo / ".AGENTS-build.lock", self.root / "holder-ready"
        holder = subprocess.Popen([sys.executable, "-c",
                                   'import fcntl, os, signal, sys; '
                                   'fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600); '
                                   'fcntl.flock(fd, fcntl.LOCK_EX); '
                                   'open(sys.argv[2], "w", encoding="utf-8").close(); signal.pause()',
                                   str(lock), str(ready)], start_new_session=True)
        self.addCleanup(self.stop_process, holder)
        try:
            self.await_path(ready, holder)
            identity = (lock.stat().st_dev, lock.stat().st_ino)
            for helper, executable in helpers:
                if not executable:
                    continue
                for phase in ("loop", "before_open", "before_flock"):
                    for signum, status in ((signal.SIGTERM, 143), (signal.SIGINT, 130)):
                        with self.subTest(helper=helper, phase=phase, signal=signum):
                            marker = self.root / f"waiter-{helper}-{phase}-{status}"
                            if helper == "perl":
                                hook = f'open(my $m, ">", {self.perl_path(marker)}) or die $!; print $m "$$\\n"; close($m);'
                                if phase != "before_flock":
                                    hook += ' sleep 60;'
                            else:
                                hook = f'open({str(marker)!r}, "w", encoding="utf-8").write(str(os.getpid()) + "\\n")'
                                if phase != "before_flock":
                                    hook += '\nimport time; time.sleep(60)'
                            self.instrument_lock_backend(helper, executable, **{phase: hook})
                            self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                            tmpdir = self.root / f"tmp-{helper}-{phase}-{status}"
                            tmpdir.mkdir()
                            waiter = self.start_build("linux", extra_env={"TMPDIR": str(tmpdir)})
                            try:
                                self.assertEqual(self.await_pid(marker, waiter), waiter.pid)
                                os.kill(waiter.pid, signum)
                                stdout, stderr = waiter.communicate(timeout=3)
                                self.assertEqual(waiter.returncode, status, stdout + stderr)
                                self.assertIsNone(holder.poll())
                                self.assertEqual((lock.stat().st_dev, lock.stat().st_ino), identity)
                                self.assertFalse(list(tmpdir.iterdir()))
                            finally:
                                self.stop_process(waiter)
                (self.root / "bin" / helper).unlink()
        finally:
            self.stop_process(holder)
            lock.unlink(missing_ok=True)

    def test_build_lock_single_open_races_retry_or_reject_without_creating_targets(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        lock = self.repo / ".AGENTS-build.lock"
        faults = (("before_open", "dangling"), ("before_open", "existing"),
                  ("before_open", "fifo"), ("before_open", "directory"),
                  ("after_open", "unlink"), ("after_open", "replace"),
                  ("after_open", "existing"), ("before_flock", "unlink"))
        for helper, executable in helpers:
            if not executable:
                continue
            for phase, fault in faults:
                with self.subTest(helper=helper, phase=phase, fault=fault):
                    marker = self.root / f"raced-{helper}-{phase}-{fault}"
                    outside = self.root / f"target-{helper}-{phase}-{fault}"
                    if fault == "existing":
                        outside.write_bytes(b"preserve external file")
                    if helper == "perl":
                        change = 'unlink($path); '
                        if fault in ("dangling", "existing"):
                            change += f'symlink({self.perl_path(outside)}, $path) or die $!;'
                        elif fault == "fifo":
                            change += 'POSIX::mkfifo($path, 0600) == 0 or die $!;'
                        elif fault == "directory":
                            change += 'mkdir($path) or die $!;'
                        elif fault == "replace":
                            change += 'open(my $new, ">", $path) or die $!; close($new);'
                        hook = (f'if (!-e {self.perl_path(marker)}) {{ '
                                f'open(my $m, ">", {self.perl_path(marker)}) or die $!; close($m); '
                                + change + ' }')
                    else:
                        change = '    if os.path.lexists(path): os.unlink(path)\n'
                        if fault in ("dangling", "existing"):
                            change += f'    os.symlink({str(outside)!r}, path)'
                        elif fault == "fifo":
                            change += '    os.mkfifo(path, 0o600)'
                        elif fault == "directory":
                            change += '    os.mkdir(path)'
                        elif fault == "replace":
                            change += '    open(path, "w", encoding="utf-8").close()'
                        hook = (f'if not os.path.exists({str(marker)!r}):\n'
                                f'    open({str(marker)!r}, "w", encoding="utf-8").close()\n' + change)
                    self.instrument_lock_backend(helper, executable, **{phase: hook})
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    retry = fault in ("unlink", "replace")
                    output = self.build("linux", ok=retry)
                    self.assertTrue(marker.exists())
                    if retry:
                        self.assertNotIn("构建锁必须是普通文件", output)
                        self.assertFalse(os.path.lexists(lock))
                    else:
                        self.assertIn("构建锁必须是普通文件", output)
                        if fault == "fifo":
                            self.assertTrue(stat.S_ISFIFO(lock.lstat().st_mode))
                        elif fault == "directory":
                            self.assertTrue(lock.is_dir())
                        else:
                            self.assertTrue(lock.is_symlink())
                        if fault == "directory":
                            lock.rmdir()
                        else:
                            lock.unlink()
                    if fault == "existing":
                        self.assertEqual(outside.read_bytes(), b"preserve external file")
                    else:
                        self.assertFalse(outside.exists())
                    self.assertFalse(list(self.repo.glob(".AGENTS-*")))
            (self.root / "bin" / helper).unlink()

    def test_pid_marker_waits_for_a_complete_numeric_line(self):
        marker = self.root / "partial-pid"
        process = subprocess.Popen([sys.executable, "-c",
                                    'import os, sys, time; value = str(os.getpid()); '
                                    'file = open(sys.argv[1], "w", encoding="utf-8"); '
                                    'file.write(value[:1]); file.flush(); time.sleep(0.15); '
                                    'file.write(value[1:] + "\\n"); file.close()', str(marker)],
                                   start_new_session=True)
        try:
            process.wait(timeout=5)
            self.assertEqual(self.await_pid(marker, process), process.pid)
            self.assertEqual(marker.read_text(encoding="utf-8"), str(process.pid) + "\n")
        finally:
            self.stop_process(process)

    def test_wait_helpers_recheck_markers_after_process_exit(self):
        marker = self.root / "exit-race"
        marker.write_text("1", encoding="utf-8")
        process = mock.Mock()
        process.poll.side_effect = lambda: (marker.write_text("12345\n", encoding="utf-8"), 0)[1]
        self.assertEqual(self.await_pid(marker, process), 12345)
        marker.unlink()
        process.poll.side_effect = lambda: (marker.touch(), 0)[1]
        self.await_path(marker, process)
        self.assertTrue(marker.exists())

    def test_build_supervisor_cleans_child_before_any_bash_trap(self):
        self.build()
        script = self.repo / "build.sh"
        pristine = script.read_text(encoding="utf-8")
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        for helper, executable in helpers:
            if not executable:
                continue
            self.instrument_lock_backend(helper, executable)
            self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
            for name, status in (("TERM", 143), ("INT", 130), ("KILL", 137), ("GROUPKILL", -9)):
                with self.subTest(helper=helper, signal=name):
                    lines = pristine.splitlines(keepends=True)
                    action = 'kill -KILL 0' if name == "GROUPKILL" else f'kill -{name} "$$"'
                    lines.insert(1, f'if [ "${{_AGENTS_BUILD_LOCK_VERIFIED:-}}" = "$$" ]; then {action}; fi\n')
                    script.write_text("".join(lines), encoding="utf-8")
                    process = self.start_build("linux")
                    try:
                        stdout, stderr = process.communicate(timeout=10)
                        self.assertEqual(process.returncode, status, stdout + stderr)
                        if name == "GROUPKILL":
                            # SIGKILL 无法执行清理；下一构建应立即重用内核已释放的锁。
                            script.write_text(pristine, encoding="utf-8")
                            self.build("linux")
                        self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                    finally:
                        self.stop_process(process)
                        script.write_text(pristine, encoding="utf-8")
            (self.root / "bin" / helper).unlink()

    def test_build_supervisor_waits_for_forwarded_signal_cleanup(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        first = self.repo / "AGENTS-LINUX.md"
        original = first.read_bytes()
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n监督进程等待回滚。\n", encoding="utf-8")
        for helper, executable in helpers:
            if not executable:
                continue
            with self.subTest(helper=helper):
                marker, gate = self.root / ("cleanup-" + helper), self.root / ("gate-" + helper)
                os.mkfifo(gate)
                self.fake_atomic_mv(after='case "$2" in */.AGENTS-LINUX.*) '
                                    f'printf "%s\\n" "$PPID" > {shlex.quote(str(marker))}; '
                                    f'IFS= read -r answer < {shlex.quote(str(gate))} ;; esac\n')
                self.instrument_lock_backend(helper, executable)
                self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                process = self.start_build("linux", "mac")
                try:
                    child = self.await_pid(marker, process)
                    self.assertNotEqual(child, process.pid)
                    self.assertNotEqual(first.read_bytes(), original)
                    lock = self.repo / ".AGENTS-build.lock"
                    inode = lock.stat().st_ino
                    os.kill(process.pid, signal.SIGTERM)
                    with self.assertRaises(subprocess.TimeoutExpired):
                        process.wait(timeout=0.2)
                    self.assertEqual(lock.stat().st_ino, inode)
                    self.release_gate(gate, process)
                    stdout, stderr = process.communicate(timeout=15)
                    self.assertEqual(process.returncode, 143, stdout + stderr)
                    self.assertEqual(first.read_bytes(), original)
                    self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                finally:
                    self.stop_process(process)
                (self.root / "bin" / helper).unlink()

    def test_build_reexec_early_signals_and_validation_errors_release_lock(self):
        self.build()
        script = self.repo / "build.sh"
        pristine = script.read_text(encoding="utf-8")
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        modes = (("header", "TERM", 143), ("header", "INT", 130),
                 ("validation", "TERM", 143), ("validation", "INT", 130),
                 ("bad-max", None, 1), ("bad-arg", None, 1))
        for helper, executable in helpers:
            if not executable:
                continue
            for phase, signame, expected in modes:
                with self.subTest(helper=helper, phase=phase, signal=signame):
                    code = pristine
                    hooks = {}
                    if phase in ("header", "validation"):
                        condition = '[ "$LOCK_TOKEN" = "$$" ]' if phase == "header" else '[ "$LOCK_OPEN" = 1 ]'
                        injection = f'if {condition}; then kill -{signame} "$$"; fi\n'
                        anchor = "# 按字节处理文本" if phase == "header" else 'MAX_BYTES="${AGENTS_MAX_BYTES-20480}"'
                        code = code.replace(anchor, injection + anchor, 1)
                    elif phase == "bad-max":
                        hooks["after_flock"] = ('$ENV{AGENTS_MAX_BYTES} = "abc";' if helper == "perl"
                                                  else 'os.environ["AGENTS_MAX_BYTES"] = "abc"')
                    else:
                        hooks["after_flock"] = ('push @args, "--unexpected";' if helper == "perl"
                                                  else 'sys.argv.append("--unexpected")')
                    script.write_text(code, encoding="utf-8")
                    self.instrument_lock_backend(helper, executable, **hooks)
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    process = self.start_build("linux")
                    try:
                        stdout, stderr = process.communicate(timeout=10)
                        self.assertEqual(process.returncode, expected, stdout + stderr)
                        if phase == "bad-max":
                            self.assertIn("必须为正整数", stderr)
                        elif phase == "bad-arg":
                            self.assertIn("未知参数", stderr)
                        self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                    finally:
                        self.stop_process(process)
                        script.write_text(pristine, encoding="utf-8")
            (self.root / "bin" / helper).unlink()

    def test_build_lock_is_readwrite_without_truncation(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        lock = self.repo / ".AGENTS-build.lock"
        for helper, executable in helpers:
            if not executable:
                continue
            with self.subTest(helper=helper):
                lock.write_bytes(b"lock-canary")
                marker = self.root / ("access-" + helper)
                if helper == "perl":
                    hook = ('my $flags = fcntl($file, Fcntl::F_GETFL(), 0); '
                            'my $mode = $flags & Fcntl::O_ACCMODE(); '
                            'seek($file, 0, 0); my $data = <$file>; '
                            f'open(my $m, ">", {self.perl_path(marker)}) or die $!; '
                            'print $m "$mode:$data"; close($m);')
                else:
                    hook = ('mode = fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE\n'
                            'os.lseek(descriptor, 0, os.SEEK_SET)\n'
                            'data = os.read(descriptor, 100).decode("utf-8")\n'
                            f'open({str(marker)!r}, "w", encoding="utf-8").write(str(mode) + ":" + data)')
                self.instrument_lock_backend(helper, executable, after_open=hook)
                self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                self.build("linux")
                self.assertEqual(marker.read_text(encoding="utf-8"), f"{os.O_RDWR}:lock-canary")
                self.assertFalse(lock.exists())
            (self.root / "bin" / helper).unlink()

    def test_build_lock_permissions_follow_umask(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        for helper, executable in helpers:
            if not executable:
                continue
            with self.subTest(helper=helper):
                marker = self.root / ("permissions-" + helper)
                if helper == "perl":
                    hook = ('my @info = stat($file); '
                            f'open(my $m, ">", {self.perl_path(marker)}) or die $!; '
                            'printf $m "%o", $info[2] & 0777; close($m);')
                else:
                    hook = f'open({str(marker)!r}, "w", encoding="utf-8").write(format(os.fstat(descriptor).st_mode & 0o777, "o"))'
                self.instrument_lock_backend(helper, executable, after_open=hook)
                self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                process = subprocess.Popen(["bash", "-c", 'umask 0002; exec bash "$@"',
                                            "bash", str(self.repo / "build.sh"), "linux"], env=self.env,
                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                           encoding="utf-8", start_new_session=True)
                try:
                    stdout, stderr = process.communicate(timeout=15)
                    self.assertEqual(process.returncode, 0, stdout + stderr)
                    self.assertEqual(marker.read_text(encoding="utf-8"), "664")
                    self.assertFalse((self.repo / ".AGENTS-build.lock").exists())
                finally:
                    self.stop_process(process)
            (self.root / "bin" / helper).unlink()

    def test_build_readonly_lock_uses_safe_fallback(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        lock = self.repo / ".AGENTS-build.lock"
        for helper, executable in helpers:
            if not executable:
                continue
            with self.subTest(helper=helper):
                lock.write_bytes(b"shared-lock")
                lock.chmod(0o444)
                marker = self.root / ("readonly-" + helper)
                replacements = {}
                hooks = {}
                if helper == "perl":
                    hooks["after_open"] = ('my $flags = fcntl($file, Fcntl::F_GETFL(), 0); '
                                           'my $mode = $flags & Fcntl::O_ACCMODE(); '
                                           'seek($file, 0, 0); my $data = <$file>; '
                                           f'open(my $m, ">", {self.perl_path(marker)}) or die $!; '
                                           'print $m "$mode:$data"; close($m);')
                else:
                    hooks["after_open"] = ('mode = fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE\n'
                                           'os.lseek(descriptor, 0, os.SEEK_SET)\n'
                                           'data = os.read(descriptor, 100).decode("utf-8")\n'
                                           f'open({str(marker)!r}, "w", encoding="utf-8").write(str(mode) + ":" + data)')
                if os.access(lock, os.W_OK):
                    # root/CAP_DAC_OVERRIDE 会绕过 0444，显式模拟内核 EACCES 来覆盖回退。
                    if helper == "perl":
                        replacements['sysopen($file, $path, O_RDWR | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0666)'] = 'do { $! = EACCES; 0 }'
                    else:
                        hooks["before_open"] = ('def readonly_open(candidate, flags, *args, _open=os.open):\n'
                                                '    if candidate == path and flags & os.O_ACCMODE == os.O_RDWR:\n'
                                                '        raise PermissionError(errno.EACCES, "模拟跨 UID 只读权限", candidate)\n'
                                                '    return _open(candidate, flags, *args)\n'
                                                'os.open = readonly_open')
                self.instrument_lock_backend(helper, executable, replacements=replacements, **hooks)
                self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                self.build("linux")
                self.assertEqual(marker.read_text(encoding="utf-8"), f"{os.O_RDONLY}:shared-lock")
                self.assertFalse(lock.exists())
            (self.root / "bin" / helper).unlink()

    def test_build_lock_unwritable_directory_fails_without_spinning(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        mode = self.repo.stat().st_mode & 0o777
        for helper, executable in helpers:
            if not executable:
                continue
            with self.subTest(helper=helper):
                hooks, replacements = {}, {}
                self.repo.chmod(0o555)
                try:
                    if os.access(self.repo, os.W_OK):
                        # 特权用户绕过 DAC 时，仍模拟真实 O_CREAT 的目录 EACCES。
                        if helper == "perl":
                            replacements['sysopen($file, $path, O_RDWR | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0666)'] = 'do { $! = EACCES; 0 }'
                        else:
                            hooks["loop"] = ('def denied_open(candidate, flags, *args, _open=os.open):\n'
                                             '    if candidate == path and flags & os.O_ACCMODE == os.O_RDWR:\n'
                                             '        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), candidate)\n'
                                             '    return _open(candidate, flags, *args)\n'
                                             'os.open = denied_open')
                    self.instrument_lock_backend(helper, executable, replacements=replacements, **hooks)
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    process = self.start_build("linux")
                    try:
                        stdout, stderr = process.communicate(timeout=3)
                        self.assertNotEqual(process.returncode, 0, stdout + stderr)
                        self.assertIn("无法打开构建锁", stderr)
                        self.assertIn("Permission denied", stderr)
                        self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                    finally:
                        self.stop_process(process)
                finally:
                    self.repo.chmod(mode)
            (self.root / "bin" / helper).unlink()

    def test_build_lock_concurrent_readonly_creation_uses_fallback(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        lock = self.repo / ".AGENTS-build.lock"
        for helper, executable in helpers:
            if not executable:
                continue
            with self.subTest(helper=helper):
                marker = self.root / ("readonly-created-" + helper)
                gate = self.root / ("readonly-release-" + helper)
                opened = self.root / ("readonly-opened-" + helper)
                release = self.root / ("readonly-finish-" + helper)
                replacements, hooks = {}, {}
                # 首次 lstat 未见文件；RW open 前让另一进程创建 0444 文件并持锁。
                wait_code = ('import os, sys, time\nfrom pathlib import Path\n'
                             'marker, gate, lock, release = map(Path, sys.argv[1:])\n'
                             'while not marker.exists(): time.sleep(0.01)\n'
                             'import fcntl\n'
                             'with open(lock, "w", encoding="utf-8") as stream:\n'
                             '    lock.chmod(0o444)\n    fcntl.flock(stream, fcntl.LOCK_EX)\n'
                             '    gate.touch()\n    while not release.exists(): time.sleep(0.01)\n')
                holder = subprocess.Popen([sys.executable, "-c", wait_code, str(marker), str(gate), str(lock), str(release)],
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                          start_new_session=True)
                self.addCleanup(self.stop_process, holder)
                if helper == "perl":
                    marker_var, gate_var = self.perl_path(marker), self.perl_path(gate)
                    replacements['sysopen($file, $path, O_RDWR | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0666)'] = (
                        f'do {{ open(my $m, ">", {marker_var}) or die $!; close($m); '
                        f'while (!-e {gate_var}) {{ select(undef, undef, undef, 0.01); }} $! = EACCES; 0 }}')
                    opened_var = self.perl_path(opened)
                    hooks["after_open"] = ('my $mode = fcntl($file, Fcntl::F_GETFL(), 0) & Fcntl::O_ACCMODE(); '
                                            f'my $temp = {opened_var} . ".tmp"; open(my $m, ">", $temp) or die $!; '
                                            f'print $m $mode; close($m); rename($temp, {opened_var}) or die $!;')
                else:
                    hooks["before_open"] = (f'with open({str(marker)!r}, "w", encoding="utf-8"): pass\n'
                                             f'while not os.path.exists({str(gate)!r}): time.sleep(0.01)\n'
                                             'def denied_open(candidate, flags, *args, _open=os.open):\n'
                                             '    if candidate == path and flags & os.O_ACCMODE == os.O_RDWR:\n'
                                             '        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), candidate)\n'
                                             '    return _open(candidate, flags, *args)\nos.open = denied_open')
                    hooks["loop"] = 'import time'
                    hooks["after_open"] = (f'with open({str(opened) + ".tmp"!r}, "w", encoding="utf-8") as stream:\n'
                                            '    stream.write(str(fcntl.fcntl(descriptor, fcntl.F_GETFL) & os.O_ACCMODE))\n'
                                            f'os.replace({str(opened) + ".tmp"!r}, {str(opened)!r})')
                self.instrument_lock_backend(helper, executable, replacements=replacements, **hooks)
                self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                process = self.start_build("linux")
                try:
                    self.await_path(opened, process)
                    self.assertIsNone(holder.poll())
                    self.assertIsNone(process.poll())
                    self.assertEqual(opened.read_text(encoding="utf-8"), str(os.O_RDONLY))
                    release.touch()
                    stdout, stderr = process.communicate(timeout=10)
                    self.assertEqual(process.returncode, 0, stdout + stderr)
                    _, holder_error = holder.communicate(timeout=3)
                    self.assertEqual(holder.returncode, 0, holder_error)
                    self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                finally:
                    self.stop_process(process)
                    self.stop_process(holder)
            (self.root / "bin" / helper).unlink()

    def test_build_private_temporary_directory_ignores_search_umask(self):
        output = self.repo / "AGENTS-LINUX.md"
        output.unlink()
        tmpdir = self.root / "search-mask-tmp"
        tmpdir.mkdir()
        original_mode = stat.S_IMODE(tmpdir.stat().st_mode)
        for args in (("linux",), ("--check", "linux")):
            result = subprocess.run(["bash", "-c", 'umask 0111; exec bash "$@"', "bash",
                                     str(self.repo / "build.sh"), *args], env=dict(self.env, TMPDIR=str(tmpdir)),
                                    capture_output=True, text=True, encoding="utf-8", timeout=15)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o666)
            self.assertEqual(stat.S_IMODE(tmpdir.stat().st_mode), original_mode)
            self.assertEqual(list(tmpdir.iterdir()), [])
            self.assertFalse(list(self.repo.glob(".AGENTS-*")))

    def test_build_preserves_permissions_and_respects_creation_umask(self):
        self.build()
        output = self.repo / "AGENTS-LINUX.md"
        module = self.repo / "src/common/communication.md"
        for mode in (0o600, 0o400, 0o4640, 0o2640):
            with self.subTest(existing_mode=oct(mode)):
                output.chmod(mode)
                module.write_text(module.read_text(encoding="utf-8") + f"\n保留权限 {mode}。\n", encoding="utf-8")
                self.build("linux")
                self.assertEqual(stat.S_IMODE(output.stat().st_mode), mode)
                self.assertIn(f"保留权限 {mode}。", output.read_text(encoding="utf-8"))
        for mask, expected in (("077", 0o600), ("022", 0o644), ("002", 0o664)):
            for link in (False, True):
                with self.subTest(umask=mask, symlink=link):
                    output.unlink()
                    if link:
                        output.symlink_to(self.repo / "AGENTS-MAC.md")
                    result = subprocess.run(["bash", "-c", 'umask "$1"; shift; exec bash "$@"',
                                             "bash", mask, str(self.repo / "build.sh"), "linux"], env=self.env,
                                            capture_output=True, text=True, encoding="utf-8", timeout=15)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertFalse(output.is_symlink())
                    self.assertEqual(stat.S_IMODE(output.stat().st_mode), expected)
                    self.assertFalse(list(self.repo.glob(".AGENTS-*")))

    def test_build_lock_permission_disappearance_retries_are_bounded(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        lock = self.repo / ".AGENTS-build.lock"
        expression = 'sysopen($file, $path, O_RDWR | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0666)'
        for helper, executable in helpers:
            if not executable:
                continue
            for fault in ("rw-once", "ro-once", "rw-repeat", "ro-repeat"):
                with self.subTest(helper=helper, fault=fault):
                    lock.write_bytes(b"readonly lock")
                    lock.chmod(0o444)
                    marker = self.root / f"disappeared-{helper}-{fault}"
                    attempts = self.root / f"attempts-{helper}-{fault}"
                    repeated = fault.endswith("repeat")
                    readonly = fault.startswith("ro")
                    hooks, replacements = {}, {}
                    if helper == "perl":
                        marker_var, attempts_var = self.perl_path(marker), self.perl_path(attempts)
                        denied = '$! = EACCES; 0'
                        if not readonly:
                            denied = (f'open(my $m, ">", {marker_var}) or die $!; close($m); '
                                      'unlink($path); $! = EACCES; 0')
                        predicate = '1' if repeated else f'!-e {marker_var}'
                        replacements[expression] = ('do { '
                                                    f'open(my $log, ">>", {attempts_var}) or die $!; print $log "rw\\n"; close($log); '
                                                    f'if ({predicate}) {{ {denied} }} else {{ {expression} }} }}')
                        if readonly:
                            replacements['sysopen($file, $path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)'] = (
                                f'do {{ open(my $m, ">", {marker_var}) or die $!; close($m); '
                                'unlink($path); $! = ENOENT; 0 }')
                        if repeated:
                            hooks["iteration"] = 'if (!-e $path) { open(my $h, ">", $path) or die $!; close($h); }'
                    else:
                        control = (f'    open({str(attempts)!r}, "a", encoding="utf-8").write("rw\\n")\n'
                                   f'    if {repeated!r} or not os.path.exists({str(marker)!r}):\n')
                        if readonly:
                            control += '        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), candidate)\n'
                        else:
                            control += (f'        open({str(marker)!r}, "w", encoding="utf-8").close()\n'
                                        '        os.unlink(path)\n'
                                        '        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), candidate)\n')
                        setup = ('raw_open = os.open\n'
                                 'def raced_open(candidate, flags, *args):\n'
                                 '    if candidate != path: return raw_open(candidate, flags, *args)\n'
                                 '    if flags & os.O_ACCMODE == os.O_RDWR:\n'
                                 + ''.join('    ' + line + '\n' for line in control.splitlines()))
                        if readonly:
                            setup += ('    if flags & os.O_ACCMODE == os.O_RDONLY:\n'
                                      f'        open({str(marker)!r}, "w", encoding="utf-8").close()\n'
                                      '        os.unlink(path)\n'
                                      '        raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), candidate)\n')
                        setup += '    return raw_open(candidate, flags, *args)\nos.open = raced_open'
                        hooks["loop"] = setup
                        if repeated:
                            hooks["iteration"] = 'if not os.path.exists(path): open(path, "w", encoding="utf-8").close()'
                    self.instrument_lock_backend(helper, executable, replacements=replacements, **hooks)
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    process = self.start_build("linux")
                    try:
                        stdout, stderr = process.communicate(timeout=3)
                        self.assertEqual(process.returncode == 0, not repeated, stdout + stderr)
                        self.assertEqual(attempts.read_text(encoding="utf-8").splitlines(), ["rw", "rw"])
                        self.assertTrue(marker.exists())
                        if repeated:
                            self.assertIn("无法打开构建锁", stderr)
                            self.assertIn("Permission denied", stderr)
                        self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                    finally:
                        self.stop_process(process)
            (self.root / "bin" / helper).unlink()

    def test_build_mktemp_signals_register_paths_before_cleanup(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        script = self.repo / "build.sh"
        script.write_text(script.read_text(encoding="utf-8").replace(
            'set -euo pipefail\n', 'set -euo pipefail\nexport BUILD_TEST_CHILD_PID="$$"\n', 1), encoding="utf-8")
        originals = {path: path.read_bytes() for path in self.repo.glob("AGENTS-*.md")}
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\nmktemp 登记信号测试。\n", encoding="utf-8")
        mktemp = shlex.quote(shutil.which("mktemp"))
        for helper, executable in helpers:
            if not executable:
                continue
            for phase in ("directory", "stage", "backup"):
                for signame, expected in (("TERM", 143), ("INT", 130)):
                    with self.subTest(helper=helper, phase=phase, signal=signame):
                        tmpdir = self.root / f"tmp-{helper}-{phase}-{signame}"
                        tmpdir.mkdir()
                        marker = tmpdir / "sent"
                        match = '[ "$1" = -d ]' if phase == "directory" else (
                            'case "$1" in */.AGENTS-LINUX.*) true ;; *) false ;; esac' if phase == "stage" else
                            'case "$1" in */.AGENTS-backup.*) true ;; *) false ;; esac')
                        self.fake_tool("mktemp", f'created="$({mktemp} "$@")" || exit $?\nprintf "%s\\n" "$created"\n'
                                       f'if {match}; then printf sent > {shlex.quote(str(marker))}; '
                                       f'kill -{signame} "$BUILD_TEST_CHILD_PID"; fi\nexit 0\n')
                        if phase == "backup":
                            (self.root / "bin/mktemp").unlink(missing_ok=True)
                            self.instrument_backup_event(helper, executable, marker, signame=signame)
                        elif phase == "stage":
                            (self.root / "bin/mktemp").unlink(missing_ok=True)
                            self.instrument_prepare_event(helper, executable, marker, signame=signame, suffix=".AGENTS-LINUX")
                        else: self.instrument_lock_backend(helper, executable)
                        self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                        process = self.start_build("linux", "mac", extra_env={"TMPDIR": str(tmpdir)})
                        try:
                            stdout, stderr = process.communicate(timeout=10)
                            self.assertEqual(process.returncode, expected, stdout + stderr)
                            self.assertTrue(marker.exists())
                            self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                            self.assertEqual([path.name for path in tmpdir.iterdir()], ["sent"])
                            for path, content in originals.items():
                                self.assertEqual(path.read_bytes(), content)
                        finally:
                            self.stop_process(process)
            (self.root / "bin" / helper).unlink()

    def test_build_mktemp_group_signals_before_output_leave_no_files(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        originals = {path: path.read_bytes() for path in self.repo.glob("AGENTS-*.md")}
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n组信号清理测试。\n", encoding="utf-8")
        for helper, executable in helpers:
            if not executable:
                continue
            for phase in ("directory", "stage", "backup"):
                with self.subTest(helper=helper, phase=phase):
                    tmpdir = self.root / f"group-tmp-{helper}-{phase}"
                    tmpdir.mkdir()
                    marker = self.root / f"group-created-{helper}-{phase}"
                    release = self.root / f"group-release-{helper}-{phase}"
                    match = '[ "$1" = -d ]' if phase == "directory" else (
                        'case "$1" in */.AGENTS-LINUX.*) true ;; *) false ;; esac' if phase == "stage" else
                        'case "$1" in */.AGENTS-backup.*) true ;; *) false ;; esac')
                    self.pause_mktemp_before_output(match, marker, release)
                    if phase == "backup":
                        (self.root / "bin/mktemp").unlink(missing_ok=True)
                        self.instrument_backup_event(helper, executable, marker, release=release)
                    elif phase == "stage":
                        (self.root / "bin/mktemp").unlink(missing_ok=True)
                        self.instrument_prepare_event(helper, executable, marker, release=release, suffix=".AGENTS-LINUX")
                    else: self.instrument_lock_backend(helper, executable)
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    process = self.start_build("linux", "mac", extra_env={"TMPDIR": str(tmpdir)})
                    try:
                        self.await_path(marker, process)
                        created = Path(marker.read_text(encoding="utf-8"))
                        self.assertTrue(created.exists())
                        os.killpg(process.pid, signal.SIGTERM)
                        release.touch()
                        stdout, stderr = process.communicate(timeout=10)
                        self.assertEqual(process.returncode, 143, stdout + stderr)
                        self.assertFalse(created.exists())
                        self.assertEqual(list(tmpdir.iterdir()), [])
                        self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                        for path, content in originals.items():
                            self.assertEqual(path.read_bytes(), content)
                    finally:
                        self.stop_process(process)
            (self.root / "bin" / helper).unlink()

    def test_deploy_caches_mv_probe_and_backs_up_late_internal_link(self):
        self.codex.mkdir()
        log = self.root / "mv-help-count"
        mv = shutil.which("mv")
        help_result = subprocess.run([mv, "--help"], capture_output=True)
        supported = b"-T" in help_result.stdout + help_result.stderr
        for kind in ("internal", "external", "late-internal"):
            with self.subTest(kind=kind):
                if self.target.exists() or self.target.is_symlink():
                    self.target.unlink()
                self.target.write_bytes(b"keep\n")
                log.write_bytes(b"")
                outside = self.root / "outside-probe"
                outside.write_bytes(b"outside")
                destination = outside if kind == "external" else self.repo / self.default_profile
                switch = f'rm -f {shlex.quote(str(self.target))}; ln -s {shlex.quote(str(destination))} {shlex.quote(str(self.target))}'
                self.fake_tool("mv", 'if [ "$1" = --help ]; then '
                               f'printf "probe\\n" >> {shlex.quote(str(log))}; '
                               + (switch + '; ' if kind != "late-internal" else '')
                               + f'printf "%s\\n" {shlex.quote("-T" if supported else "BSD mv")}; exit 0; fi\n'
                               f'exec {shlex.quote(mv)} "$@"\n')
                script = self.repo / "deploy-agents.sh"
                original = script.read_text(encoding="utf-8")
                if kind == "late-internal":
                    anchor = '  check_target_types\n  if skip_uninstall_symlink; then return 0; fi'
                    self.assertIn(anchor, original)
                    script.write_text(original.replace(anchor, '  check_target_types\n  ' + switch + '\n  if skip_uninstall_symlink; then return 0; fi', 1), encoding="utf-8")
                try:
                    self.deploy("--no-git-pull", "--no-dev-link", "--no-env-file", ok=kind == "internal")
                    self.assertEqual(log.read_text(encoding="utf-8").splitlines(), ["probe"])
                    backups = list(self.codex.glob("AGENTS.md.bak-*"))
                    if kind != "internal":
                        self.assertEqual(os.readlink(self.target), str(destination))
                        self.assertFalse(backups)
                    else:
                        self.assertFalse(self.target.is_symlink())
                        self.assertEqual(len(backups), 1)
                        self.assertEqual(os.readlink(backups[0]), str(destination))
                    for backup in backups:
                        backup.unlink()
                    self.assertEqual(outside.read_bytes(), b"outside")
                finally:
                    script.write_text(original, encoding="utf-8")

    def test_environment_link_races_are_rejected_after_mkdir_and_before_replace(self):
        self.codex.mkdir()
        envfile = self.codex / "agent-env.sh"
        outside = self.root / "external-env"
        outside.write_bytes(b"external environment")
        for phase in ("mkdir", "write", "probe"):
            for dangling in (False, True):
                with self.subTest(phase=phase, dangling=dangling):
                    destination = self.root / "missing-env" if dangling else outside
                    envfile.unlink(missing_ok=True)
                    switch = f'rm -f {shlex.quote(str(envfile))}; ln -s {shlex.quote(str(destination))} {shlex.quote(str(envfile))}'
                    name = {"mkdir": "mkdir", "write": "sed", "probe": "mv"}[phase]
                    executable = shutil.which(name)
                    if phase == "mkdir":
                        body = f'{shlex.quote(executable)} "$@" || exit $?\n' + switch + '\n'
                    elif phase == "write":
                        body = f'{shlex.quote(executable)} "$@" || exit $?\nif [ ! -L {shlex.quote(str(envfile))} ]; then ' + switch + '; fi\n'
                    else:
                        body = 'if [ "$1" = --help ]; then ' + switch + '; printf "%s\\n" -T; exit 0; fi\n' + f'exec {shlex.quote(executable)} "$@"\n'
                    self.fake_tool(name, body)
                    tmpdir = self.root / f"env-race-{phase}-{dangling}"
                    tmpdir.mkdir()
                    output = self.deploy("--no-git-pull", "--no-dev-link", ok=False, env=dict(self.env, TMPDIR=str(tmpdir)))
                    self.assertIn("是软链接，未改动", output)
                    self.assertEqual(os.readlink(envfile), str(destination))
                    self.assertEqual(outside.read_bytes(), b"external environment")
                    self.assertFalse(list(self.codex.glob(".agent-env.sh.*")))
                    self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))
                    self.assertEqual(list(tmpdir.iterdir()), [])
                    (self.root / "bin" / name).unlink()

    def test_uninstall_midflight_link_is_never_migrated(self):
        self.codex.mkdir()
        source_path = self.repo / self.default_profile
        content = source_path.read_bytes()
        script = self.repo / "deploy-agents.sh"
        original = script.read_text(encoding="utf-8")
        switch = f'rm -f {shlex.quote(str(self.target))}; ln -s {shlex.quote(str(source_path))} {shlex.quote(str(self.target))}'
        for phase in ("scan", "write", "final"):
            with self.subTest(phase=phase):
                self.target.unlink(missing_ok=True)
                self.target.write_text(f"@{source_path}\n", encoding="utf-8")
                if phase == "final":
                    anchor = '  check_target_types\n  if skip_uninstall_symlink; then return 0; fi'
                    script.write_text(original.replace(anchor, '  check_target_types\n  ' + switch + '\n  if skip_uninstall_symlink; then return 0; fi', 1), encoding="utf-8")
                elif phase == "write":
                    anchor = '  if skip_uninstall_symlink; then return 0; fi\n  [ "$UNINSTALL" = 1 ] || check_agents_symlink_target\n  assert_rendered_state\n  if [ "$UNINSTALL" = 0 ]'
                    self.assertIn(anchor, original)
                    script.write_text(original.replace(anchor, '  ' + switch + '\n' + anchor, 1), encoding="utf-8")
                else:
                    name = "awk"
                    self.fake_tool(name, f'{shlex.quote(shutil.which(name))} "$@" || exit $?\n' + switch + '\n')
                output = self.deploy("--uninstall")
                self.assertIn("卸载未改动链接", output)
                self.assertNotIn("卸载后没有其他内容", output)
                self.assertNotIn("已将旧软链接备份", output)
                self.assertEqual(os.readlink(self.target), str(source_path))
                self.assertEqual(source_path.read_bytes(), content)
                self.assertFalse(list(self.codex.glob("AGENTS.md.bak-*")))
                self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))
                script.write_text(original, encoding="utf-8")
                if phase == "scan":
                    (self.root / "bin" / name).unlink()

    def test_owner_write_umask_does_not_break_build_or_deployment(self):
        self.build()
        output = self.repo / "AGENTS-LINUX.md"
        output.unlink()
        self.assertFalse(self.codex.exists())
        module = self.repo / "src/common/communication.md"
        for updating in (False, True):
            with self.subTest(updating=updating):
                if updating:
                    output.chmod(0o600)
                    self.target.chmod(0o400)
                    module.write_text(module.read_text(encoding="utf-8") + "\n缺少属主写权限掩码测试。\n", encoding="utf-8")
                commands = ((self.repo / "build.sh", "linux"),
                            (self.repo / "deploy-agents.sh", "--no-git-pull", "--no-dev-link", "--profile",
                             "AGENTS-MAC.md" if updating else "AGENTS-LINUX.md"))
                for command in commands:
                    result = subprocess.run(["bash", "-c", 'umask 0200; exec bash "$@"', "bash", *map(str, command)],
                                            env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=15)
                    self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600 if updating else 0o466)
                self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o400 if updating else 0o600)
                self.assertEqual(stat.S_IMODE((self.codex / "agent-env.sh").stat().st_mode), 0o600)
                self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))
                self.assertFalse(list(self.codex.glob(".agent-env.sh.*")))

    def test_deploy_rechecks_links_before_backup_and_replacement(self):
        self.codex.mkdir()
        script = self.repo / "deploy-agents.sh"
        original_script = script.read_text(encoding="utf-8")
        (self.repo / ".git").mkdir()
        outside = self.root / "outside-configuration"
        outside.write_bytes(b"external configuration\n")
        missing = self.root / "missing-configuration"
        original = (self.repo / self.default_profile).read_bytes()
        executables = {name: shutil.which(name) for name in ("cp", "awk")}
        for phase in ("pull", "render", "backup"):
            for dangling in (False, True):
                with self.subTest(phase=phase, dangling=dangling):
                    if self.target.is_symlink() or self.target.exists():
                        self.target.unlink()
                    self.target.symlink_to(self.repo / self.default_profile)
                    destination = missing if dangling else outside
                    switch = f'rm -f {shlex.quote(str(self.target))} && ln -s {shlex.quote(str(destination))} {shlex.quote(str(self.target))}'
                    if phase == "pull":
                        self.fake_tool("git", switch + '\n')
                    elif phase == "render":
                        self.fake_tool("awk", f'{shlex.quote(executables["awk"])} "$@" || exit $?\n' + switch + '\n')
                    else:
                        script.write_text(original_script.replace('    backup_agents_symlink "$RENDERED_STATE"\n',
                                          '    backup_agents_symlink "$RENDERED_STATE"\n    ' + switch + '\n', 1), encoding="utf-8")
                    tmpdir = self.root / f"link-recheck-{phase}-{dangling}"
                    tmpdir.mkdir()
                    args = ["--no-dev-link", "--no-env-file"]
                    if phase != "pull":
                        args.append("--no-git-pull")
                    output = self.deploy(*args, ok=False, env=dict(self.env, TMPDIR=str(tmpdir)))
                    self.assertIn("外部或失效软链接，未改动", output)
                    self.assertTrue(self.target.is_symlink())
                    self.assertEqual(os.readlink(self.target), str(destination))
                    self.assertEqual(outside.read_bytes(), b"external configuration\n")
                    self.assertEqual((self.repo / self.default_profile).read_bytes(), original)
                    self.assertFalse(list(self.codex.glob("AGENTS.md.bak-*")))
                    self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))
                    self.assertEqual(list(tmpdir.iterdir()), [])
                    if phase == "backup": script.write_text(original_script, encoding="utf-8")
                    else: (self.root / "bin" / {"pull": "git", "render": "awk"}[phase]).unlink()

    def test_deploy_mktemp_signals_clean_preview_and_apply_paths(self):
        for phase in ("preview", "agents", "environment"):
            for group in (False, True):
                with self.subTest(phase=phase, process_group=group):
                    tmpdir = self.root / f"deploy-tmp-{phase}-{group}"
                    tmpdir.mkdir()
                    marker = self.root / f"deploy-created-{phase}-{group}"
                    release = self.root / f"deploy-release-{phase}-{group}"
                    suffix = {"preview": "agents-preview", "agents": ".AGENTS.md", "environment": ".agent-env.sh"}[phase]
                    helper = "perl" if shutil.which("perl") else "python3"
                    self.instrument_prepare_event(helper, shutil.which(helper), marker, release=release, deploy=True, suffix=suffix)
                    original = self.target.read_bytes() if self.target.exists() else None
                    process = subprocess.Popen(["bash", str(self.repo / "deploy-agents.sh"), "--no-git-pull",
                                                "--no-dev-link"], env=dict(self.env, TMPDIR=str(tmpdir)),
                                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                               encoding="utf-8", start_new_session=True)
                    self.addCleanup(self.stop_process, process)
                    try:
                        self.await_path(marker, process)
                        created = Path(marker.read_text(encoding="utf-8"))
                        self.assertTrue(created.exists())
                        if group:
                            os.killpg(process.pid, signal.SIGTERM)
                        else:
                            process.send_signal(signal.SIGTERM)
                        release.touch()
                        stdout, stderr = process.communicate(timeout=10)
                        self.assertEqual(process.returncode, 143, stdout + stderr)
                        self.assertFalse(created.exists())
                        self.assertEqual(list(tmpdir.iterdir()), [])
                        self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))
                        self.assertFalse(list(self.codex.glob(".agent-env.sh.*")))
                        self.assertFalse(list(self.codex.glob("AGENTS.md.bak-*")))
                        self.assertEqual(self.target.read_bytes() if self.target.exists() else None, original)
                    finally:
                        self.stop_process(process)

    def test_perl_hooks_preserve_non_ascii_temporary_paths(self):
        executable = shutil.which("perl")
        if not executable:
            self.skipTest("本机未安装 Perl")
        base = self.root / "中文 临时路径"
        base.mkdir()
        project = base / "配置仓库"
        shutil.copytree(self.repo, project)
        tmpdir = base / "渲染缓存"
        tmpdir.mkdir()
        marker = base / "完整标记"
        original_repo = self.repo
        self.repo = project
        try:
            hook = f'open(my $m, ">", {self.perl_path(marker)}) or die $!; print $m "path-ok"; close($m);'
            self.instrument_lock_backend("perl", executable, after_open=hook)
            self.build(extra_env={"TMPDIR": str(tmpdir)})
            self.assertEqual(marker.read_text(encoding="utf-8"), "path-ok")
            self.assertEqual(list(tmpdir.iterdir()), [])
            self.assertFalse(list(project.glob(".AGENTS-*")))
            self.build("--check", extra_env={"TMPDIR": str(tmpdir)})
        finally:
            self.repo = original_repo

    def test_build_lock_missing_parent_fails_without_retrying_forever(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        for helper, executable in helpers:
            if not executable:
                continue
            with self.subTest(helper=helper):
                moved = self.root / ("moved-" + helper)
                if helper == "perl":
                    hook = f'rename({self.perl_path(self.repo)}, {self.perl_path(moved)}) or die $!;'
                else:
                    hook = f'os.rename({str(self.repo)!r}, {str(moved)!r})'
                self.instrument_lock_backend(helper, executable, before_open=hook)
                self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                process = self.start_build("linux")
                try:
                    stdout, stderr = process.communicate(timeout=3)
                    self.assertNotEqual(process.returncode, 0, stdout + stderr)
                    self.assertIn("无法打开构建锁", stderr)
                    self.assertFalse((moved / ".AGENTS-build.lock").exists())
                finally:
                    self.stop_process(process)
                    if moved.exists():
                        moved.rename(self.repo)
                (self.root / "bin" / helper).unlink()

    def test_build_lock_reexec_inherits_fd9_and_cleans_owned_signals(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        for helper, executable in helpers:
            if not executable:
                continue
            for mode in ("fd9", "TERM", "INT"):
                with self.subTest(helper=helper, mode=mode):
                    marker = self.root / f"owned-{helper}-{mode}"
                    if mode == "fd9":
                        if helper == "perl":
                            before = 'my @reserved; while (1) { open(my $h, "<", "/dev/null") or die $!; push @reserved, $h; last if fileno($h) >= 8; }'
                            after = f'open(my $m, ">", {self.perl_path(marker)}) or die $!; print $m fileno($file); close($m);'
                        else:
                            before = 'reserved = []\nwhile not reserved or reserved[-1] < 8:\n    reserved.append(os.open(os.devnull, os.O_RDONLY))'
                            after = f'open({str(marker)!r}, "w", encoding="utf-8").write(str(descriptor))'
                        self.instrument_lock_backend(helper, executable, before_open=before, after_open=after)
                    else:
                        if helper == "perl":
                            hook = f'open(my $m, ">", {self.perl_path(marker)}) or die $!; print $m "$$\\n"; close($m); sleep 60;'
                        else:
                            hook = f'open({str(marker)!r}, "w", encoding="utf-8").write(str(os.getpid()) + "\\n")\nimport time; time.sleep(60)'
                        self.instrument_lock_backend(helper, executable, after_flock=hook)
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    process = self.start_build("linux")
                    try:
                        if mode == "fd9":
                            stdout, stderr = process.communicate(timeout=15)
                            self.assertEqual(process.returncode, 0, stdout + stderr)
                            self.assertEqual(marker.read_text(encoding="utf-8"), "9")
                        else:
                            self.assertEqual(self.await_pid(marker, process), process.pid)
                            os.kill(process.pid, signal.SIGTERM if mode == "TERM" else signal.SIGINT)
                            stdout, stderr = process.communicate(timeout=3)
                            self.assertEqual(process.returncode, 143 if mode == "TERM" else 130, stdout + stderr)
                        self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                    finally:
                        self.stop_process(process)
            (self.root / "bin" / helper).unlink()

    def test_build_default_platform_discovery_waits_for_lock(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        lock = self.repo / ".AGENTS-build.lock"
        for helper, executable in helpers:
            if not executable:
                continue
            with self.subTest(helper=helper):
                ready, queued = self.root / ("holder-" + helper), self.root / ("queued-" + helper)
                holder = subprocess.Popen([sys.executable, "-c",
                                           'import fcntl, os, signal, sys; '
                                           'fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600); '
                                           'fcntl.flock(fd, fcntl.LOCK_EX); '
                                           'open(sys.argv[2], "w", encoding="utf-8").close(); signal.pause()',
                                           str(lock), str(ready)], start_new_session=True)
                self.addCleanup(self.stop_process, holder)
                if helper == "perl":
                    hook = f'open(my $m, ">", {self.perl_path(queued)}) or die $!; print $m "$$\\n"; close($m);'
                else:
                    hook = f'open({str(queued)!r}, "w", encoding="utf-8").write(str(os.getpid()) + "\\n")'
                self.instrument_lock_backend(helper, executable, before_flock=hook)
                self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                tmpdir = self.root / ("default-" + helper)
                tmpdir.mkdir()
                process = None
                try:
                    self.await_path(ready, holder)
                    process = self.start_build(extra_env={"TMPDIR": str(tmpdir)})
                    self.assertEqual(self.await_pid(queued, process), process.pid)
                    self.assertEqual(list(tmpdir.iterdir()), [])
                    platform = self.repo / "src/platform" / ("late_" + helper)
                    platform.mkdir()
                    (platform / "title.md").write_text("# 等锁后发现的平台\n", encoding="utf-8")
                    (platform / "manifest.txt").write_text(f"platform/{platform.name}/title.md\n", encoding="utf-8")
                    self.stop_process(holder)
                    stdout, stderr = process.communicate(timeout=15)
                    self.assertEqual(process.returncode, 0, stdout + stderr)
                    output = self.repo / ("AGENTS-" + platform.name.upper() + ".md")
                    self.assertTrue(output.is_file())
                    self.assertIn("# 等锁后发现的平台", output.read_text(encoding="utf-8"))
                    self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                    self.assertFalse(list(tmpdir.iterdir()))
                    self.build("--check")
                finally:
                    self.stop_process(holder)
                    if process is not None:
                        self.stop_process(process)
                (self.root / "bin" / helper).unlink()

    def test_build_locks_before_rendering_so_waiter_reads_new_source(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        wc = shlex.quote(shutil.which("wc"))
        module = self.repo / "src/common/communication.md"
        original = module.read_text(encoding="utf-8")
        for helper, executable in helpers:
            if not executable:
                continue
            with self.subTest(helper=helper):
                base = self.root / ("render-" + helper)
                base.mkdir()
                ready, queued, rendered_b, gate = (base / name for name in ("ready", "queued", "rendered-b", "gate"))
                os.mkfifo(gate)
                old, new = f"old-source-{helper}", f"new-source-{helper}"
                module.write_text(original + "\n" + old + "\n", encoding="utf-8")
                self.fake_tool("wc", f'{wc} "$@" || exit $?\nif [ "${{BUILD_TEST_ROLE:-}}" = A ]; then '
                               f'printf ready > {shlex.quote(str(ready))}; IFS= read -r answer < {shlex.quote(str(gate))}; '
                               'elif [ "${BUILD_TEST_ROLE:-}" = B ]; then '
                               f'printf rendered > {shlex.quote(str(rendered_b))}; fi\n')
                self.fake_tool(helper, 'if [ "${BUILD_TEST_ROLE:-}" = B ] && [ "$3" = acquire ]; then '
                               f'printf queued > {shlex.quote(str(queued))}; fi\n'
                               f'exec {shlex.quote(executable)} "$@"\n')
                self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                tmp_a, tmp_b = base / "tmp-a", base / "tmp-b"
                tmp_a.mkdir()
                tmp_b.mkdir()
                first = self.start_build("linux", extra_env={"BUILD_TEST_ROLE": "A", "TMPDIR": str(tmp_a)})
                second = None
                try:
                    self.await_path(ready, first)
                    self.assertTrue((self.repo / ".AGENTS-build.lock").is_file())
                    cached = next(tmp_a.glob("agents-build.*/linux.md")).read_text(encoding="utf-8")
                    self.assertIn(old, cached)
                    module.write_text(original + "\n" + new + "\n", encoding="utf-8")
                    second = self.start_build("linux", extra_env={"BUILD_TEST_ROLE": "B", "TMPDIR": str(tmp_b)})
                    self.await_path(queued, second)
                    self.assertFalse(rendered_b.exists())
                    with self.assertRaises(subprocess.TimeoutExpired):
                        second.wait(timeout=0.2)
                    self.release_gate(gate, first)
                    stdout_a, stderr_a = first.communicate(timeout=15)
                    stdout_b, stderr_b = second.communicate(timeout=15)
                    self.assertEqual(first.returncode, 0, stdout_a + stderr_a)
                    self.assertEqual(second.returncode, 0, stdout_b + stderr_b)
                    self.assertTrue(rendered_b.exists())
                    final = (self.repo / "AGENTS-LINUX.md").read_text(encoding="utf-8")
                    self.assertIn(new, final)
                    self.assertNotIn(old, final)
                    self.assertIn("已生成：AGENTS-LINUX.md", stdout_b)
                    self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                finally:
                    self.stop_process(first)
                    if second is not None:
                        self.stop_process(second)
                (self.root / "bin" / helper).unlink()

    def test_build_lock_after_sigkill_does_not_leave_a_stale_deadlock(self):
        self.build()
        lock = self.repo / ".AGENTS-build.lock"
        ready = self.root / "lock-ready"
        process = subprocess.Popen([sys.executable, "-c",
                                    'import fcntl, os, signal, sys; '
                                    'fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600); '
                                    'fcntl.flock(fd, fcntl.LOCK_EX); '
                                    'open(sys.argv[2], "w", encoding="utf-8").close(); signal.pause()',
                                    str(lock), str(ready)], start_new_session=True)
        try:
            deadline = time.monotonic() + 10
            while not ready.exists():
                self.assertIsNone(process.poll())
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.01)
            process.kill()
            process.wait(timeout=5)
            self.assertTrue(lock.is_file())
            self.build("linux")
            self.assertFalse(lock.exists())
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)

    def test_build_lock_rejects_links_and_special_files_without_following(self):
        self.build()
        lock = self.repo / ".AGENTS-build.lock"
        outside = self.root / "outside-lock"
        outside.write_bytes(b"do not truncate")
        for kind in ("link", "broken-link", "directory", "fifo"):
            with self.subTest(kind=kind):
                if kind in ("link", "broken-link"):
                    lock.symlink_to(outside if kind == "link" else self.root / "missing-lock")
                elif kind == "directory":
                    lock.mkdir()
                else:
                    os.mkfifo(lock)
                output = self.build("linux", ok=False)
                self.assertIn("构建锁必须是普通文件", output)
                self.build("--check", "linux")
                self.assertEqual(outside.read_bytes(), b"do not truncate")
                self.assertTrue(os.path.lexists(lock))
                if kind == "directory":
                    lock.rmdir()
                else:
                    lock.unlink()
        self.assertFalse(list(self.repo.glob(".AGENTS-*")))

    def test_build_duplicate_platforms_publish_once_and_roll_back_once(self):
        self.build()
        first = self.repo / "AGENTS-LINUX.md"
        originals = {p: p.read_bytes() for p in self.repo.glob("AGENTS-*.md")}
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n重复平台参数测试。\n", encoding="utf-8")
        for missing in (False, True):
            with self.subTest(missing=missing):
                if missing:
                    first.unlink()
                tmpdir = self.root / ("duplicates-" + str(missing))
                tmpdir.mkdir()
                marker = tmpdir / "stages"
                self.fake_atomic_mv(before='case "$2" in */.AGENTS-LINUX.*) '
                                    f'printf "%s\\n" {shlex.quote(str(self.repo))}/.AGENTS-LINUX.* > {shlex.quote(str(marker))} ;; '
                                    '*/.AGENTS-MAC.*) exit 9 ;; esac\n')
                output = self.build("linux", "linux/", "mac", "linux", ok=False, extra_env={"TMPDIR": str(tmpdir)})
                self.assertIn("发布失败", output)
                self.assertNotIn("回滚失败", output)
                self.assertNotIn("未删除", output)
                self.assertNotIn("未覆盖", output)
                self.assertEqual(len(marker.read_text(encoding="utf-8").splitlines()), 1)
                for path, content in originals.items():
                    if path == first and missing:
                        self.assertFalse(path.exists())
                    else:
                        self.assertEqual(path.read_bytes(), content)
                self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                self.assertFalse(list(tmpdir.glob("agents-build.*")))
                if missing:
                    first.write_bytes(originals[first])
        marker = self.root / "published"
        self.fake_atomic_mv(after=f'printf "%s\\n" "$3" >> {shlex.quote(str(marker))}\n')
        output = self.build("linux", "linux", "mac", "mac/")
        self.assertEqual(output.count("已生成：AGENTS-LINUX.md"), 1)
        self.assertEqual(output.count("已生成：AGENTS-MAC.md"), 1)
        self.assertEqual(marker.read_text(encoding="utf-8").splitlines(),
                         [str(self.repo / "AGENTS-LINUX.md"), str(self.repo / "AGENTS-MAC.md")])
        checked = self.build("--check", "linux", "linux", "mac")
        self.assertEqual(checked.count("一致：AGENTS-LINUX.md"), 1)
        self.assertEqual(checked.count("一致：AGENTS-MAC.md"), 1)
        self.assertFalse(list(self.repo.glob(".AGENTS-*")))

    def test_build_invalid_input_and_orphans(self):
        self.build()
        self.build("--check")
        self.build("linux/")
        for value in ("abc", "", "0", "-1", "1.5"):
            self.build("--check", ok=False, extra_env={"AGENTS_MAX_BYTES": value})
        for value in ("/", "..", "../linux"):
            self.build(value, ok=False)
        for name in ("AGENTS-custom.md", "AGENTS-ORPHAN.md"):
            path = self.repo / name
            path.write_text("# orphan\n", encoding="utf-8")
            self.build(ok=False)
            path.unlink()
        path = self.repo / "AGENTS-ORPHAN.md"
        path.symlink_to(self.root / "missing")
        self.build(ok=False)

    def test_build_failures_leave_all_outputs_unchanged(self):
        self.build()
        original = {p: p.read_bytes() for p in self.repo.glob("AGENTS-*.md")}
        manifest = self.repo / "src/platform/windows/manifest.txt"
        title = self.repo / "src/platform/windows/title.md"
        for path, content in ((manifest, None), (manifest, "missing.md\n"), (title, "    # code\n"), (title, "")):
            old = path.read_bytes()
            if content is None:
                path.unlink()
            else:
                path.write_text(content, encoding="utf-8")
            self.build(ok=False)
            self.assertTrue(all(p.read_bytes() == value for p, value in original.items()))
            path.write_bytes(old)
        self.build(ok=False, extra_env={"AGENTS_MAX_BYTES": "10"})
        self.assertTrue(all(p.read_bytes() == value for p, value in original.items()))
        output = self.repo / "AGENTS-WINDOWS.md"
        output.unlink()
        output.mkdir()
        self.build(ok=False)
        self.assertEqual(list(output.iterdir()), [])
        output.rmdir()
        os.mkfifo(output)
        self.build(ok=False)
        self.assertFalse(list(self.repo.glob(".AGENTS-*")))

    def test_build_empty_modules_and_precise_directive_filter(self):
        platform = self.repo / "src/platform/demo"
        platform.mkdir()
        (platform / "manifest.txt").write_text("platform/demo/title.md\nplatform/demo/empty.md\nplatform/demo/body.md\n", encoding="utf-8")
        (platform / "title.md").write_text("# 示例", encoding="utf-8")
        (platform / "empty.md").write_text(" \n\t\n", encoding="utf-8")
        (platform / "body.md").write_text("<!-- markdownlint-disable-file MD041 -->\n正文\n<!-- markdownlint-disable MD013 -->", encoding="utf-8")
        self.build("demo")
        result = (self.repo / "AGENTS-DEMO.md").read_text(encoding="utf-8")
        self.assertNotIn("\n\n\n", result)
        self.assertNotIn("disable-file", result)
        self.assertIn("disable MD013", result)
        self.assertTrue(result.endswith("\n"))

    def test_build_rejects_escaping_modules(self):
        manifest = self.repo / "src/platform/linux/manifest.txt"
        outside = self.repo / "outside.md"
        outside.write_text("# 外部模块\n", encoding="utf-8")
        src = self.repo / "src"
        (src / "file-link.md").symlink_to(outside)
        directory = self.root / "outside-dir"
        directory.mkdir()
        (directory / "module.md").write_text("# 外部模块\n", encoding="utf-8")
        (src / "dir-link").symlink_to(directory, target_is_directory=True)
        original = (self.repo / "AGENTS-LINUX.md").read_bytes()
        for module in ("../outside.md", "file-link.md", "dir-link/module.md"):
            manifest.write_text(module + "\n", encoding="utf-8")
            self.build("linux", ok=False)
            self.assertEqual((self.repo / "AGENTS-LINUX.md").read_bytes(), original)
            self.assertFalse(list(self.repo.glob(".AGENTS-*")))

    def test_build_output_failure_before_trailing_manifest_comment(self):
        platform = self.repo / "src/platform/linux"
        (platform / "title.md").write_text("# 标题\n", encoding="utf-8")
        (platform / "body.md").write_text("FAULT_BODY\n", encoding="utf-8")
        (platform / "manifest.txt").write_text("platform/linux/title.md\nplatform/linux/body.md\n# 末尾注释不能掩盖写失败\n", encoding="utf-8")
        marker = self.root / "write-failed"
        hook = self.root / "fault.sh"
        # 在真实构建中让正文只写出一部分后失败；此前的一级标题和生成提示均已写入。
        hook.write_text('''printf() {
  if [ "$1" = '%s\\n' ] && [ "${2-}" = FAULT_BODY ]; then
    builtin printf '%s' PARTIAL
    : > "$FAULT_MARKER"
    return 1
  fi
  builtin printf "$@"
}
''', encoding="utf-8")
        original = (self.repo / "AGENTS-LINUX.md").read_bytes()
        self.build("linux", ok=False, extra_env={"BASH_ENV": str(hook), "FAULT_MARKER": str(marker)})
        self.assertTrue(marker.exists())
        self.assertEqual((self.repo / "AGENTS-LINUX.md").read_bytes(), original)
        self.assertFalse(list(self.repo.glob(".AGENTS-*")))

    def test_build_link_with_trailing_lf_cannot_read_trimmed_candidate(self):
        src = self.repo / "src"
        manifest = src / "platform/linux/manifest.txt"
        manifest.write_text("reference.md\n", encoding="utf-8")
        (src / "candidate.md").write_text("# 不应误读的候选内容\n", encoding="utf-8")
        original = (self.repo / "AGENTS-LINUX.md").read_bytes()
        for ending in ("\n", "\r", "\n\n"):
            actual = src / ("candidate.md" + ending)
            actual.write_text("# 带换行文件名的不同内容\n", encoding="utf-8")
            link = src / "reference.md"
            link.symlink_to(actual.name)
            self.build("linux", ok=False)
            self.assertEqual((self.repo / "AGENTS-LINUX.md").read_bytes(), original)
            link.unlink()
        (src / "reference.md").write_text("# 有效基线\n", encoding="utf-8")
        self.build("linux")
        for directory in (src, src / "platform", src / "platform/linux"):
            actual_dir = directory.with_name(directory.name + "-tail\n")
            directory.rename(actual_dir)
            directory.symlink_to(actual_dir.name, target_is_directory=True)
            self.assertIn("CR 或 LF", self.build("linux", ok=False))
            directory.unlink()
            actual_dir.rename(directory)
        script_dir = self.root / "script-tail\n"
        script_dir.mkdir()
        script = script_dir / "build.sh"
        shutil.copy2(self.repo / "build.sh", script)
        result = subprocess.run(["bash", str(script)], env=self.env, capture_output=True, timeout=15)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("不允许包含".encode(), result.stderr)

    def test_build_second_publish_failure_rolls_back(self):
        self.build()
        originals = {p: p.read_bytes() for p in self.repo.glob("AGENTS-*.md")}
        # 改变公共模块，确保至少两个产物需要发布。
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n回滚测试。\n", encoding="utf-8")
        marker = self.root / "failed"
        self.fake_atomic_mv(before=f'case "$2" in */.AGENTS-MAC.*) touch "{marker}"; exit 9 ;; esac\n')
        for missing_first in (False, True):
            first = self.repo / "AGENTS-LINUX.md"
            if missing_first:
                first.unlink()
            self.build("linux", "mac", ok=False)
            self.assertTrue(marker.exists())
            for path, data in originals.items():
                if path == first and missing_first:
                    self.assertFalse(path.exists())
                else:
                    self.assertEqual(path.read_bytes(), data)
            self.assertFalse(list(self.repo.glob(".AGENTS-*")))

    def test_atomic_replace_interpreter_fallbacks_and_build_rollback(self):
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        for name, executable in helpers:
            if not executable:
                continue
            with self.subTest(helper=name):
                tool = directory / name
                tool.symlink_to(executable)
                self.deploy("--no-git-pull", "--no-dev-link", "--no-env-file")
                self.deploy("--no-git-pull", "--no-dev-link", "--no-env-file", "--profile", "AGENTS-MAC.md")
                self.assertEqual(self.target.read_bytes(), f"@{self.repo}/AGENTS-MAC.md\n".encode("utf-8"))
                self.build()
                originals = {p: p.read_bytes() for p in self.repo.glob("AGENTS-*.md")}
                module = self.repo / "src/common/communication.md"
                module.write_text(module.read_text(encoding="utf-8") + f"\n{name} 回退测试。\n", encoding="utf-8")
                tool.unlink()
                # 两个解释器的调用形状均为 -e/-c、代码、源路径、目标路径。
                tool.write_text('#!/bin/sh\nif [ "$3" = commit ]; then case "$4" in */AGENTS-MAC.md) exit 9 ;; esac; fi\n'
                                f'exec {shlex.quote(executable)} "$@"\n', encoding="utf-8")
                tool.chmod(0o755)
                output = self.build("linux", "mac", ok=False)
                self.assertIn("发布失败", output)
                self.assertNotIn("回滚失败", output)
                for path, content in originals.items():
                    self.assertEqual(path.read_bytes(), content)
                self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                self.assertFalse((self.home / "unsafe-mv-called").exists())
                tool.unlink()

    def test_owned_file_restore_reports_mismatch_and_action_failure_separately(self):
        source = (self.repo / "build.sh").read_text(encoding="utf-8")
        function = "owned_file() {" + source.split("owned_file() {", 1)[1].split("\nbuild_file_state()", 1)[0]
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        target, rendered = self.root / "owned", self.root / "rendered"
        target.write_bytes(b"generated\n")
        rendered.write_bytes(target.read_bytes())

        def operation(*args):
            return subprocess.run(["bash", "-c", function + '\nowned_file "$@"', "bash", *map(str, args)],
                                  env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=15)

        for helper, executable in helpers:
            if not executable:
                continue
            with self.subTest(helper=helper):
                tool = directory / helper
                tool.symlink_to(executable)
                identity = operation("identity", target)
                self.assertEqual(identity.returncode, 0, identity.stderr)
                mismatch = operation("restore", target, identity.stdout + "-different", rendered, self.root / "missing-backup")
                self.assertEqual(mismatch.returncode, 10, mismatch.stderr)
                self.assertIn("核验失败", mismatch.stderr)
                failure = operation("restore", target, identity.stdout, rendered, self.root / "missing-backup", "missing")
                self.assertEqual(failure.returncode, 10, failure.stderr)
                self.assertIn("核验失败", failure.stderr)
                self.assertEqual(target.read_bytes(), rendered.read_bytes())
                tool.unlink()

    def test_build_publish_directory_race_rolls_back_previous_outputs(self):
        self.build()
        originals = {p: p.read_bytes() for p in self.repo.glob("AGENTS-*.md")}
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n发布目录竞态测试。\n", encoding="utf-8")
        tmpdir = self.root / "build-tmp"
        tmpdir.mkdir()
        self.fake_atomic_mv(before='case "$2" in */.AGENTS-MAC.*) rm -f "$3" && mkdir "$3" || exit $? ;; esac\n')
        output = self.build("linux", "mac", ok=False, extra_env={"TMPDIR": str(tmpdir)})
        self.assertIn("发布失败", output)
        self.assertNotIn("已生成", output)
        self.assertEqual((self.repo / "AGENTS-LINUX.md").read_bytes(), originals[self.repo / "AGENTS-LINUX.md"])
        target = self.repo / "AGENTS-MAC.md"
        self.assertTrue(target.is_dir())
        self.assertEqual(list(target.iterdir()), [])
        # 第二项未曾成功发布，不回滚其目录；成功发布的前序项恢复后清理暂存。
        self.assertNotIn("回滚失败", output)
        self.assertFalse(list(tmpdir.glob("agents-build.*")))
        self.assertFalse(list(self.repo.glob(".AGENTS-*")))

    def test_build_rollback_directory_race_keeps_recovery_files(self):
        self.build()
        originals = {p: p.read_bytes() for p in self.repo.glob("AGENTS-*.md")}
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n回滚目录竞态测试。\n", encoding="utf-8")
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        first = self.repo / "AGENTS-LINUX.md"
        for helper, executable in helpers:
            if not executable:
                continue
            for operation in ("restore", "unlink"):
                with self.subTest(helper=helper, operation=operation):
                    if operation == "unlink":
                        first.unlink()
                    tmpdir = self.root / f"rollback-{helper}-{operation}"
                    tmpdir.mkdir()
                    marker = tmpdir / "called"
                    self.fake_atomic_mv(before='case "$2" in */.AGENTS-MAC.*) exit 9 ;; esac\n')
                    self.fake_tool(helper, f'if [ "$3" = {operation} ] && [ "$4" = {shlex.quote(str(first))} ]; then '
                                   'rm -f "$4" && mkdir "$4" || exit $?; '
                                   f'printf "%s" {operation} > {shlex.quote(str(marker))}; fi\n'
                                   f'exec {shlex.quote(executable)} "$@"\n')
                    # 单独选择 Perl / Python，避免 Python 用例仍被宿主 Perl 接管。
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    output = self.build("linux", "mac", ok=False, extra_env={"TMPDIR": str(tmpdir)})
                    self.assertIn("发布失败", output)
                    self.assertIn("核验失败", output)
                    self.assertIn("未覆盖并发文件" if operation == "restore" else "未删除", output)
                    self.assertIn("保留渲染暂存目录", output)
                    self.assertNotIn("已生成", output)
                    self.assertEqual(marker.read_text(encoding="utf-8"), operation)
                    self.assertTrue(first.is_dir())
                    self.assertEqual(list(first.iterdir()), [])
                    self.assertTrue(list(tmpdir.glob("agents-build.*")))
                    if operation == "restore":
                        self.assertIn(originals[first], [p.read_bytes() for p in self.repo.glob(".AGENTS-backup.*")])
                        self.assertRegex(output, rf"保留备份：{re.escape(str(self.repo))}/\.AGENTS-backup\.[^ \n]+ -> {re.escape(str(first))}")
                    self.assertFalse((self.repo / ".AGENTS-build.lock").exists())
                    self.assertEqual((self.repo / "AGENTS-MAC.md").read_bytes(), originals[self.repo / "AGENTS-MAC.md"])
                    (self.root / "bin" / helper).unlink()
                    first.rmdir()
                    first.write_bytes(originals[first])
                    for path in self.repo.glob(".AGENTS-*"):
                        path.unlink()

    def test_deployment_commit_preserves_last_moment_changes(self):
        self.codex.mkdir()
        source = self.repo / self.default_profile
        original_source = source.read_bytes()
        outside = self.root / "commit-outside"
        outside.write_bytes(b"external")
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        for helper, executable in helpers:
            if not executable:
                continue
            cases = (("install", "missing", "file"), ("install", "missing", "symlink"),
                     ("install", "file", "file"), ("install", "file", "same-size"), ("install", "file", "preserve-time"), ("install", "file", "permissions"), ("install", "file", "symlink"),
                     ("install", "symlink", "file"), ("uninstall", "file", "file"),
                     ("uninstall", "file", "symlink"), ("environment", "missing", "file"),
                     ("environment", "missing", "symlink"), ("environment", "file", "file"),
                     ("environment", "file", "symlink"), ("environment", "file", "same-size"), ("environment", "file", "permissions"))
            for operation, initial, mutation in cases:
                with self.subTest(helper=helper, operation=operation, initial=initial, mutation=mutation):
                    envfile = self.codex / "agent-env.sh"
                    for path in (self.target, envfile):
                        path.unlink(missing_ok=True)
                    destination = envfile if operation == "environment" else self.target
                    if initial == "file":
                        destination.write_text(f"keep\n@{source}\n", encoding="utf-8")
                        destination.chmod(0o644)
                    elif initial == "symlink":
                        destination.symlink_to(source)
                    saved = destination.read_bytes() if mutation == "permissions" else (b"q" * len(destination.read_bytes()) if mutation in ("same-size", "preserve-time") else b"saved concurrently")
                    marker = self.root / f"commit-{helper}-{operation}-{initial}-{mutation}"
                    if helper == "perl":
                        change = ('unlink($path); ' + (f'symlink({self.perl_path(outside)}, $path) or die $!; ' if mutation == "symlink" else
                                  'open(my $h, ">", $path) or die $!; print $h "saved concurrently"; close($h); '))
                        if mutation in ("same-size", "preserve-time"):
                            change = 'my $length = -s $path; select(undef, undef, undef, 0.01); open(my $h, ">", $path) or die $!; print $h "q" x $length; close($h); '
                        if mutation == "preserve-time":
                            change = 'my @times = Time::HiRes::stat($path); ' + change + 'Time::HiRes::utime($times[8], $times[9], $path) or die $!; '
                        if mutation == "permissions":
                            change = 'chmod(0600, $path) or die $!; '
                        change += f'open(my $m, ">", {self.perl_path(marker)}) or die $!; close($m); '
                        insertion = 'my ($path) = $ARGV[1]; ' + change
                        # 创建路径的目标是最后一项；state/commit 路径只在 commit 时变更。
                        code = 'import os, sys\na = sys.argv[1:]\n'
                        code += f'if len(a) > 3 and a[2] == "commit" and a[3] == {str(destination)!r}:\n'
                        code += f'    a[1] = a[1].replace("my $current = state($path);", {insertion!r} + "my $current = state($path);", 1)\n'
                        create_hook = 'my $path = $output; ' + change
                        code += f'elif len(a) > 3 and a[3] == {str(destination)!r} and "my ($stage, $output, $expected_stage) = @ARGV;" in a[1]:\n'
                        code += f'    a[1] = a[1].replace("if (!link($stage, $output))", {create_hook!r} + "if (!link($stage, $output))", 1)\n'
                    else:
                        change = 'if os.path.lexists(path): os.unlink(path)\n'
                        change += (f'os.symlink({str(outside)!r}, path)\n' if mutation == "symlink" else
                                   'with open(path, "wb") as stream: stream.write(b"saved concurrently")\n')
                        if mutation in ("same-size", "preserve-time"):
                            change = 'import time\nlength = os.stat(path).st_size\ntime.sleep(0.01)\nwith open(path, "wb") as stream: stream.write(b"q" * length)\n'
                        if mutation == "preserve-time":
                            change = 'times = os.stat(path)\n' + change + 'os.utime(path, ns=(times.st_atime_ns, times.st_mtime_ns))\n'
                        if mutation == "permissions":
                            change = 'os.chmod(path, 0o600)\n'
                        change += f'with open({str(marker)!r}, "w", encoding="utf-8"): pass\n'
                        code = 'import os, sys\na = sys.argv[1:]\n'
                        code += f'if len(a) > 3 and a[2] == "commit" and a[3] == {str(destination)!r}:\n'
                        code += f'    a[1] = a[1].replace("current = state(path)", {change!r} + "current = state(path)", 1)\n'
                        create_hook = 'path = output\n' + change
                        code += f'elif len(a) > 4 and a[4] == {str(destination)!r} and "mode, stage, output, *values = sys.argv[1:]" in a[1]:\n'
                        code += f'    a[1] = a[1].replace("if mode == \\"link\\":", {create_hook!r} + "if mode == \\"link\\":", 1)\n'
                    code += f'os.execv({executable!r}, [{executable!r}, *a])\n'
                    wrapper = self.root / f"commit-wrapper-{helper}.py"
                    wrapper.write_text(code, encoding="utf-8")
                    self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    args = ["--no-git-pull", "--no-dev-link"]
                    if operation != "environment":
                        args.append("--no-env-file")
                    if operation == "uninstall":
                        args.append("--uninstall")
                    skipped = operation == "uninstall" and mutation == "symlink"
                    log = self.deploy(*args, ok=skipped)
                    self.assertTrue(marker.exists(), log)
                    if mutation == "symlink":
                        self.assertEqual(os.readlink(destination), str(outside))
                    else:
                        self.assertEqual(destination.read_bytes(), saved)
                        if mutation == "permissions": self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)
                    if skipped:
                        self.assertIn("卸载未改动链接", log)
                        self.assertNotIn("卸载后没有其他内容", log)
                    self.assertEqual(source.read_bytes(), original_source)
                    self.assertEqual(outside.read_bytes(), b"external")
                    self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))
                    self.assertFalse(list(self.codex.glob(".agent-env.sh.*")))
                    self.assertFalse(list(self.codex.glob("AGENTS.md.bak-*")))
            (self.root / "bin" / helper).unlink()

    def test_deployment_render_and_preview_versions_are_bound(self):
        self.codex.mkdir()
        profile = self.repo / self.default_profile
        awk = shutil.which("awk")
        original = (self.repo / "deploy-agents.sh").read_text(encoding="utf-8")
        for phase in ("render", "preview"):
            for initial in ("file", "missing", "symlink"):
                if phase == "render" and initial != "file":
                    continue
                with self.subTest(phase=phase, initial=initial):
                    self.target.unlink(missing_ok=True)
                    if initial == "file":
                        self.target.write_bytes(b"before\n")
                        self.target.chmod(0o644)
                    elif initial == "symlink":
                        self.target.symlink_to(profile)
                    switch = f'rm -f {shlex.quote(str(self.target))}; printf "concurrent user rules" > {shlex.quote(str(self.target))}'
                    if phase == "render":
                        self.fake_tool("awk", f'{shlex.quote(awk)} "$@" || exit $?\n' + switch + '\n')
                    else:
                        (self.repo / "deploy-agents.sh").write_text(original.replace('apply_agents "$PREVIEW_FILE"\nwarn_override',
                            switch + '\napply_agents "$PREVIEW_FILE"\nwarn_override', 1), encoding="utf-8")
                    log = self.deploy("--no-git-pull", "--no-dev-link", "--no-env-file", ok=False)
                    self.assertIn("并发修改", log)
                    self.assertEqual(self.target.read_bytes(), b"concurrent user rules")
                    self.assertFalse(list(self.codex.glob("AGENTS.md.bak-*")))
                    self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))
                    (self.repo / "deploy-agents.sh").write_text(original, encoding="utf-8")
                    if phase == "render":
                        (self.root / "bin/awk").unlink()

    def test_build_deleted_during_preparation_is_not_revived_and_links_migrate(self):
        self.build()
        target = self.repo / "AGENTS-LINUX.md"
        original = target.read_bytes()
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n准备阶段删除测试。\n", encoding="utf-8")
        helper = "perl" if shutil.which("perl") else "python3"
        executable = shutil.which(helper)
        self.fake_tool(helper, f'if [ "$3" = prepare ]; then rm -f {shlex.quote(str(target))}; fi\nexec {shlex.quote(executable)} "$@"\n')
        output = self.build("linux", ok=False)
        self.assertIn("并发修改", output)
        self.assertFalse(target.exists())
        self.assertFalse(list(self.repo.glob(".AGENTS-*")))
        (self.root / "bin" / helper).unlink()
        target.write_bytes(original)
        self.build("linux")
        same = self.root / "same-output"
        same.write_bytes(target.read_bytes())
        target.unlink()
        target.symlink_to(same)
        self.assertIn("不一致", self.build("--check", "linux", ok=False))
        self.build("linux")
        self.assertFalse(target.is_symlink())
        self.assertEqual(target.read_bytes(), same.read_bytes())

    def test_build_backup_itself_is_verified_before_rollback(self):
        self.build()
        staging_tmp = self.root / "backup-tamper-tmp"
        staging_tmp.mkdir()
        (self.repo / "AGENTS-LINUX.md").chmod(0o644)
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        originals = {p: p.read_bytes() for p in self.repo.glob("AGENTS-*.md")}
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n备份归属保护测试。\n", encoding="utf-8")
        for helper, executable in helpers:
            if not executable: continue
            for mutation in ("content", "mode", "symlink"):
                with self.subTest(helper=helper, mutation=mutation):
                    marker = self.root / f"backup-mutated-{helper}-{mutation}"
                    change = ('printf wrong-backup > "$7"' if mutation == "content" else
                              ('chmod 600 "$7"' if mutation == "mode" else
                               'rm -f "$7" && ln -s "$HOME/wrong-link" "$7"'))
                    self.fake_tool(helper, 'if [ "$3" = restore ]; then ' + change + '; '
                                   f'printf changed > {shlex.quote(str(marker))}; fi\nexec {shlex.quote(executable)} "$@"\n')
                    self.fake_atomic_mv(before='case "$2" in */.AGENTS-MAC.*) exit 9 ;; esac\n')
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    output = self.build("linux", "mac", ok=False, extra_env={"TMPDIR": str(staging_tmp)})
                    self.assertTrue(marker.exists(), output)
                    self.assertIn("备份身份或内容已改变", output)
                    self.assertIn("保留渲染暂存目录", output)
                    self.assertTrue(list(staging_tmp.glob("agents-build.*")))
                    self.assertIn(str(staging_tmp), output)
                    first = self.repo / "AGENTS-LINUX.md"
                    self.assertIn("备份归属保护测试。", first.read_text(encoding="utf-8"))
                    self.assertNotEqual(first.read_bytes(), b"wrong-backup")
                    self.assertFalse(first.is_symlink())
                    self.assertTrue(list(self.repo.glob(".AGENTS-backup.*")))
                    self.assertFalse((self.repo / ".AGENTS-build.lock").exists())
                    for path in self.repo.glob(".AGENTS-*"): path.unlink()
                    for path, content in originals.items():
                        path.write_bytes(content)
                        path.chmod(0o644)
            (self.root / "bin" / helper).unlink()

    def test_build_commit_verifies_concurrent_content_and_mode_in_process(self):
        self.build()
        originals = {p: p.read_bytes() for p in self.repo.glob("AGENTS-*.md")}
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n提交终检测试。\n", encoding="utf-8")
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        target = self.repo / "AGENTS-MAC.md"
        for helper, executable in helpers:
            if not executable: continue
            for mutation in ("content", "mode"):
                with self.subTest(helper=helper, mutation=mutation):
                    target.chmod(0o644)
                    wrapper = self.root / "build-final-check.py"
                    code = ('import os, sys\na=sys.argv[1:]\n'
                            f'if len(a)>3 and a[2]=="commit" and a[3]=={str(target)!r}:\n')
                    code += ('    with open(a[3], "wb") as stream: stream.write(b"concurrent-save")\n' if mutation == "content" else
                             '    os.chmod(a[3], 0o600)\n')
                    code += f'os.execv({executable!r}, [{executable!r}, *a])\n'
                    wrapper.write_text(code, encoding="utf-8")
                    self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    output = self.build("linux", "mac", ok=False)
                    self.assertIn("并发修改", output)
                    self.assertIn("发布失败", output)
                    self.assertEqual(target.read_bytes(), b"concurrent-save" if mutation == "content" else originals[target])
                    if mutation == "mode": self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
                    self.assertEqual((self.repo / "AGENTS-LINUX.md").read_bytes(), originals[self.repo / "AGENTS-LINUX.md"])
                    self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                    target.chmod(0o644)
                    target.write_bytes(originals[target])
            (self.root / "bin" / helper).unlink()

    def test_fallback_safe_dd_rejects_fifo_links_and_new_inode(self):
        mv = shutil.which("gmv") or shutil.which("mv")
        if b"-T" not in subprocess.run([mv, "--help"], capture_output=True).stdout:
            self.skipTest("本机没有 GNU mv -T")
        directory = self.restricted_rename_path()
        (directory / "mv").write_text('#!/bin/sh\nif [ "$1" = --help ]; then printf "%s\\n" -T; exit 0; fi\n'
                                      f'exec {shlex.quote(mv)} "$@"\n', encoding="utf-8")
        self.env["PATH"] = str(directory)
        self.codex.mkdir()
        outside = self.root / "fallback-outside"
        outside.write_bytes(b"outside")
        dd = shutil.which("gdd") or shutil.which("dd")
        for kind in ("fifo", "symlink", "unsupported-dd", "unsupported-stat", "new-inode"):
            with self.subTest(kind=kind):
                self.target.unlink(missing_ok=True)
                self.target.write_bytes(b"keep\n")
                self.target.chmod(0o644)
                marker = self.root / f"dd-race-{kind}"
                if kind == "new-inode":
                    old = self.target.stat().st_ino
                    self.fake_tool("awk", f'{shlex.quote(shutil.which("awk"))} "$@" || exit $?\n'
                                   f'cp -p {shlex.quote(str(self.target))} {shlex.quote(str(marker))}; '
                                   f'{shlex.quote(mv)} -f {shlex.quote(str(marker))} {shlex.quote(str(self.target))}\n')
                elif kind == "unsupported-stat":
                    self.fake_tool("stat", 'if [ "$1" = -f ]; then printf "%s\\n" ext2/ext3; exit 0; fi\nexit 7\n')
                else:
                    action = (f'rm -f "$candidate"; {shlex.quote(shutil.which("mkfifo"))} "$candidate"' if kind == "fifo" else
                              ('rm -f "$candidate"; ln -s ' + shlex.quote(str(outside)) + ' "$candidate"' if kind == "symlink" else 'exit 7'))
                    self.fake_tool("dd", 'candidate=""\nfor arg in "$@"; do case "$arg" in if=*) candidate="${arg#if=}" ;; esac; done\n'
                                   f'if [ "$candidate" = {shlex.quote(str(self.target))} ] && [ ! -e {shlex.quote(str(marker))} ]; then '
                                   f'printf changed > {shlex.quote(str(marker))}; ' + action + '; fi\n'
                                   f'exec {shlex.quote(dd)} "$@"\n')
                self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                output = self.deploy("--no-git-pull", "--no-dev-link", "--no-env-file", ok=False)
                self.assertNotIn("已更新", output)
                if kind == "fifo": self.assertTrue(stat.S_ISFIFO(self.target.lstat().st_mode))
                elif kind == "symlink": self.assertEqual(os.readlink(self.target), str(outside))
                else:
                    self.assertEqual(self.target.read_bytes(), b"keep\n")
                    if kind == "new-inode": self.assertNotEqual(self.target.stat().st_ino, old)
                self.assertEqual(outside.read_bytes(), b"outside")
                self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))
                (self.root / "bin" / ("awk" if kind == "new-inode" else ("stat" if kind == "unsupported-stat" else "dd"))).unlink()

    def test_dev_symlink_race_never_creates_a_link_inside_directory(self):
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        home_dev = self.home / "dev"
        for helper, executable in helpers:
            if not executable: continue
            with self.subTest(helper=helper):
                wrapper = self.root / "dev-link-wrapper.py"
                detection = '"symlink($ARGV[0]" in a[1]' if helper == "perl" else '"os.symlink(sys.argv[1]" in a[1]'
                wrapper.write_text('import os, sys\na=sys.argv[1:]\n'
                                   f'if len(a)>3 and {detection} and a[-1]=={str(home_dev)!r}: os.mkdir(a[-1])\n'
                                   f'os.execv({executable!r}, [{executable!r}, *a])\n', encoding="utf-8")
                self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                output = self.deploy("--no-git-pull", "--no-env-file", "--dev-root", str(self.root / "actual-dev"), ok=False)
                self.assertTrue(home_dev.is_dir(), output)
                self.assertEqual(list(home_dev.iterdir()), [])
                self.assertNotIn("已创建开发目录软链接", output)
                home_dev.rmdir()
            (self.root / "bin" / helper).unlink()
        # 同样验证无解释器的 GNU ln -sT 分支。
        ln = shutil.which("gln") or shutil.which("ln")
        marker = self.root / "gnu-dev-link-called"
        self.fake_tool("ln", 'if [ "$1" = -sT ]; then '
                       'destination="$3"; [ "$2" != -- ] || destination="$4"; '
                       f'printf called > {shlex.quote(str(marker))}; mkdir "$destination" || exit $?; fi\n'
                       f'exec {shlex.quote(ln)} "$@"\n')
        self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
        output = self.deploy("--no-git-pull", "--no-env-file", "--dev-root", str(self.root / "actual-dev"), ok=False)
        self.assertTrue(marker.exists(), output)
        self.assertTrue(home_dev.is_dir())
        self.assertEqual(list(home_dev.iterdir()), [])

    def test_perl_unsupported_link_without_python_does_not_retry_ln(self):
        perl = shutil.which("perl")
        if not perl: self.skipTest("本机无 Perl")
        directory = self.restricted_rename_path()
        source = (self.repo / "deploy-agents.sh").read_text(encoding="utf-8")
        function = "atomic_create_file() {" + source.split("atomic_create_file() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
        wrapper = self.root / "unsupported-perl-link.py"
        wrapper.write_text('import os, sys\na=sys.argv[1:]\n'
                           'a[1]=a[1].replace("link($stage, $output)", "do { $! = EXDEV; 0 }", 1)\n'
                           f'os.execv({perl!r}, [{perl!r}, *a])\n', encoding="utf-8")
        self.fake_tool("perl", f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
        marker = self.root / "unexpected-ln"
        self.fake_tool("ln", f'printf called > {shlex.quote(str(marker))}\nexit 9\n')
        self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
        stage, output = self.root / "unsupported-stage", self.root / "unsupported-output"
        stage.write_bytes(b"generated")
        result = subprocess.run(["bash", "-c", function + '\nMV_SUPPORTS_T=1; atomic_create_file "$1" "$2"',
                                 "bash", str(stage), str(output)], env=self.env, capture_output=True,
                                text=True, encoding="utf-8", timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("需要 Python 3", result.stderr)
        self.assertFalse(marker.exists())
        self.assertFalse(output.exists())
        self.assertEqual(stage.read_bytes(), b"generated")

    def test_readme_existing_install_refuses_concurrent_file_save(self):
        text = (REPO / "README.md").read_text(encoding="utf-8").split("## 手动安装方式", 1)[1]
        code = text.split("```bash\n", 2)[2].split("```", 1)[0]
        self.codex.mkdir()
        (self.home / "mmm-agents").symlink_to(self.repo, target_is_directory=True)
        self.target.write_bytes(b"original\n")
        cat = shutil.which("cat")
        self.fake_tool("cat", f'{shlex.quote(cat)} "$@" || exit $?\n'
                       'case "$1" in */.AGENTS.snapshot.*) '
                       f'printf saved-concurrently > {shlex.quote(str(self.target))} ;; esac\n')
        result = subprocess.run(["bash", "-c", code], env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=10)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("并发修改", result.stderr)
        self.assertEqual(self.target.read_bytes(), b"saved-concurrently")
        self.assertFalse(list(self.codex.glob(".AGENTS.*")))

    def test_build_render_late_targets_and_backed_versions_are_protected(self):
        self.build()
        originals = {path: path.read_bytes() for path in self.repo.glob("AGENTS-*.md")}
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n渲染前状态和备份版本测试。\n", encoding="utf-8")
        target = self.repo / "AGENTS-MAC.md"
        awk = shlex.quote(shutil.which("awk"))
        outside = self.root / "render-late-outside"
        outside.write_bytes(b"external")
        for phase in ("render-file", "render-link", "backed-content", "backed-mode"):
            with self.subTest(phase=phase):
                target.unlink()
                marker = self.root / phase
                if phase.startswith("render"):
                    action = (f'printf other-process > {shlex.quote(str(target))}' if phase == "render-file" else
                              f'ln -s {shlex.quote(str(outside))} {shlex.quote(str(target))}')
                    self.fake_tool("awk", f'if [ ! -e {shlex.quote(str(marker))} ]; then {action}; touch {shlex.quote(str(marker))}; fi\nexec {awk} "$@"\n')
                else:
                    target.write_bytes(originals[target])
                    target.chmod(0o644)
                    action = (f'printf saved-after-backup > {shlex.quote(str(target))}' if phase == "backed-content" else
                              f'chmod 600 {shlex.quote(str(target))}')
                    self.fake_atomic_mv(after='case "$2" in */.AGENTS-LINUX.*) ' + action + f'; touch {shlex.quote(str(marker))} ;; esac\n')
                output = self.build("linux", "mac", ok=False)
                self.assertTrue(marker.exists(), output)
                self.assertNotIn("已生成", output)
                if phase == "render-link":
                    self.assertEqual(os.readlink(target), str(outside))
                else:
                    self.assertEqual(target.read_bytes(), b"other-process" if phase == "render-file" else
                                     (b"saved-after-backup" if phase == "backed-content" else originals[target]))
                    if phase == "backed-mode":
                        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
                for path, content in originals.items():
                    if path != target: self.assertEqual(path.read_bytes(), content)
                self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                if phase.startswith("render"):
                    (self.root / "bin/awk").unlink()

    def test_snapshot_render_never_reads_aba_path_content(self):
        self.codex.mkdir()
        self.target.write_bytes(b"keep-A\n")
        held = self.root / "held-A"
        marker = self.root / "aba-ran"
        awk = shlex.quote(shutil.which("awk"))
        mv = shlex.quote(shutil.which("mv"))
        path = shlex.quote(str(self.target))
        self.fake_tool("awk", f'if [ ! -e {shlex.quote(str(marker))} ]; then\n'
                       f'{mv} {path} {shlex.quote(str(held))} || exit $?\nprintf B-content > {path}\n'
                       f'{awk} "$@"; result=$?\nrm -f {path}\n{mv} {shlex.quote(str(held))} {path} || exit $?\n'
                       f'touch {shlex.quote(str(marker))}\nexit "$result"\nfi\nexec {awk} "$@"\n')
        self.deploy("--no-git-pull", "--no-dev-link", "--no-env-file")
        self.assertTrue(marker.exists())
        self.assertIn(b"keep-A\n", self.target.read_bytes())
        self.assertNotIn(b"B-content", self.target.read_bytes())
        self.assertFalse(held.exists())
        self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))

    def test_uninstall_deleted_target_is_never_created_again(self):
        self.codex.mkdir()
        profile = self.repo / self.default_profile
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        for helper, executable in helpers:
            if not executable: continue
            for phase in ("snapshot", "scan", "commit"):
                with self.subTest(helper=helper, phase=phase):
                    self.target.write_text(f"@{profile}\n", encoding="utf-8")
                    marker = self.root / f"deleted-{helper}-{phase}"
                    if phase == "scan":
                        self.fake_tool("awk", f'{shlex.quote(shutil.which("awk"))} "$@" || exit $?\n'
                                       f'rm -f {shlex.quote(str(self.target))}\nprintf deleted > {shlex.quote(str(marker))}\n')
                    wrapper = self.root / "delete-target-wrapper.py"
                    wrapper.write_text('import os, sys\na=sys.argv[1:]\n'
                                       f'if len(a)>3 and a[2]=={phase!r} and a[3]=={str(self.target)!r}:\n'
                                       '    os.unlink(a[3])\n'
                                       f'    with open({str(marker)!r}, "w", encoding="utf-8"): pass\n'
                                       f'os.execv({executable!r}, [{executable!r}, *a])\n', encoding="utf-8")
                    self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    log = self.deploy("--uninstall", ok=phase == "snapshot")
                    self.assertTrue(marker.exists(), log)
                    self.assertFalse(self.target.exists())
                    self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))
                    self.assertFalse(list(self.codex.glob("AGENTS.md.bak-*")))
                    if phase == "scan": (self.root / "bin/awk").unlink()
            (self.root / "bin" / helper).unlink()

    def test_uninstall_skip_commit_restores_and_obeys_signal_traps(self):
        self.codex.mkdir()
        profile = self.repo / self.default_profile
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        script = self.repo / "deploy-agents.sh"
        original = script.read_text(encoding="utf-8")
        for helper, executable in helpers:
            if not executable: continue
            for signame, number in (("INT", 2), ("TERM", 15)):
                for timing in ("pending", "after-return"):
                    with self.subTest(helper=helper, signal=signame, timing=timing):
                        self.target.unlink(missing_ok=True)
                        self.target.write_text(f"@{profile}\n", encoding="utf-8")
                        code = ('import os, sys\na=sys.argv[1:]\n'
                                f'if len(a)>3 and a[2]=="commit" and a[3]=={str(self.target)!r}:\n'
                                f'    os.unlink(a[3]); os.symlink({str(profile)!r}, a[3])\n')
                        if timing == "pending": code += f'    os.kill(os.getppid(), {number})\n'
                        code += f'os.execv({executable!r}, [{executable!r}, *a])\n'
                        wrapper = self.root / "skip-signal-wrapper.py"
                        wrapper.write_text(code, encoding="utf-8")
                        self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                        self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                        if timing == "after-return":
                            script.write_text(original.replace('warn_override() {\n', 'warn_override() {\n  kill -' + signame + ' "$$"\n', 1), encoding="utf-8")
                        result = subprocess.run(["bash", str(script), "--uninstall"], env=self.env,
                                                capture_output=True, text=True, encoding="utf-8", timeout=10,
                                                start_new_session=True)
                        self.assertEqual(result.returncode, 128 + number, result.stdout + result.stderr)
                        self.assertEqual(os.readlink(self.target), str(profile))
                        self.assertIn("卸载未改动链接", result.stderr)
                        self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))
                        self.assertFalse(list(self.codex.glob("AGENTS.md.bak-*")))
                        script.write_text(original, encoding="utf-8")
            (self.root / "bin" / helper).unlink()

    def test_gnu_mv_only_fallback_install_update_uninstall_and_conflicts(self):
        mv = shutil.which("gmv") or shutil.which("mv")
        ln = shutil.which("gln") or shutil.which("ln")
        if b"-T" not in subprocess.run([mv, "--help"], capture_output=True).stdout:
            self.skipTest("本机没有 GNU mv -T")
        directory = self.restricted_rename_path()
        marker = self.root / "fallback-mv-called"
        tool = directory / "mv"
        tool.write_text('#!/bin/sh\nif [ "$1" = --help ]; then printf "%s\\n" -T; exit 0; fi\n'
                        f'printf "mv\\n" >> {shlex.quote(str(marker))}\nexec {shlex.quote(mv)} "$@"\n', encoding="utf-8")
        (directory / "ln").unlink()
        (directory / "ln").symlink_to(ln)
        self.env["PATH"] = str(directory)
        self.deploy("--no-git-pull", "--no-dev-link")
        self.assertEqual(self.target.read_text(encoding="utf-8"), f"@{self.repo}/{self.default_profile}\n")
        self.deploy("--no-git-pull", "--no-dev-link", "--profile", "AGENTS-MAC.md")
        self.assertEqual(self.target.read_text(encoding="utf-8"), f"@{self.repo}/AGENTS-MAC.md\n")
        self.assertTrue(marker.exists())
        self.target.write_text(f"keep\n@{self.repo}/AGENTS-MAC.md\n", encoding="utf-8")
        self.deploy("--uninstall")
        self.assertEqual(self.target.read_bytes(), b"keep\n")
        for mutation in ("content", "permissions"):
            self.target.chmod(0o644)
            self.target.write_bytes(b"keep\n")
            action = (f'printf concurrent > {shlex.quote(str(self.target))}' if mutation == "content" else
                      f'chmod 600 {shlex.quote(str(self.target))}')
            self.fake_tool("awk", f'{shlex.quote(shutil.which("awk"))} "$@" || exit $?\n' + action + '\n')
            self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
            self.assertIn("并发修改", self.deploy("--no-git-pull", "--no-dev-link", "--no-env-file", ok=False))
            self.assertEqual(self.target.read_bytes(), b"concurrent" if mutation == "content" else b"keep\n")
            if mutation == "permissions": self.assertEqual(stat.S_IMODE(self.target.stat().st_mode), 0o600)
            (self.root / "bin/awk").unlink()
        self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))
        self.assertFalse(list(self.codex.glob(".agent-env.sh.*")))

    def test_build_first_observation_does_not_adopt_late_stage_targets(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        originals = {path: path.read_bytes() for path in self.repo.glob("AGENTS-*.md")}
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n准备阶段迟到产物测试。\n", encoding="utf-8")
        target = self.repo / "AGENTS-MAC.md"
        outside = self.root / "late-stage-outside"
        outside.write_bytes(b"external")
        for helper, executable in helpers:
            if not executable:
                continue
            for kind in ("regular", "symlink"):
                with self.subTest(helper=helper, kind=kind):
                    target.unlink()
                    create = (f'printf other-process > {shlex.quote(str(target))}' if kind == "regular" else
                              f'{shlex.quote(shutil.which("ln"))} -s {shlex.quote(str(outside))} {shlex.quote(str(target))}')
                    self.fake_tool(helper, 'if [ "$3" = prepare ]; then case "$4" in */.AGENTS-MAC) ' + create + '; esac; fi\n'
                                   f'exec {shlex.quote(executable)} "$@"\n')
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    log = self.build("linux", "mac", ok=False)
                    self.assertIn("发布失败", log)
                    self.assertNotIn("已生成", log)
                    self.assertNotIn("回滚失败", log)
                    if kind == "regular":
                        self.assertEqual(target.read_bytes(), b"other-process")
                    else:
                        self.assertEqual(os.readlink(target), str(outside))
                    for path, content in originals.items():
                        if path != target:
                            self.assertEqual(path.read_bytes(), content)
                    self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                    self.assertEqual(outside.read_bytes(), b"external")
                    target.unlink()
                    target.write_bytes(originals[target])
            (self.root / "bin" / helper).unlink()

    def test_build_new_publication_preserves_concurrent_existing_targets(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        originals = {path: path.read_bytes() for path in self.repo.glob("AGENTS-*.md")}
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n仅新建原子发布测试。\n", encoding="utf-8")
        outside = self.root / "other-process-data"
        outside.write_bytes(b"other-process")
        missing = self.root / "dangling-destination"
        for helper, executable in helpers:
            if not executable:
                continue
            self.fake_tool(helper, f'exec {shlex.quote(executable)} "$@"\n')
            for platform in ("linux", "mac"):
                target = self.repo / f"AGENTS-{platform.upper()}.md"
                for kind in ("regular", "symlink", "dangling"):
                    with self.subTest(helper=helper, platform=platform, concurrent_type=kind):
                        target.unlink()
                        quoted = shlex.quote(str(target))
                        create = (f'printf other-process > {quoted}' if kind == "regular" else
                                  f'{shlex.quote(shutil.which("ln"))} -s {shlex.quote(str(outside if kind == "symlink" else missing))} {quoted}')
                        self.fake_atomic_mv(before=f'case "$2" in */.AGENTS-{platform.upper()}.*) {create} ;; esac\n')
                        self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                        log = self.build("linux", "mac", ok=False)
                        self.assertIn("发布失败", log)
                        self.assertNotIn("已生成", log)
                        self.assertNotIn("回滚失败", log)
                        if kind == "regular":
                            self.assertEqual(target.read_bytes(), b"other-process")
                        else:
                            self.assertTrue(target.is_symlink())
                            self.assertEqual(os.readlink(target), str(outside if kind == "symlink" else missing))
                        for path, content in originals.items():
                            if path != target:
                                self.assertEqual(path.read_bytes(), content)
                        self.assertEqual(outside.read_bytes(), b"other-process")
                        self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                        target.unlink()
                        target.write_bytes(originals[target])
            (self.root / "bin" / helper).unlink()

    def test_atomic_create_exclusive_kernel_fallback_fails_closed(self):
        source = (self.repo / "build.sh").read_text(encoding="utf-8")
        function = "atomic_create_file() {" + source.split("atomic_create_file() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
        self.assertNotIn("os.rename(", function)
        self.assertNotIn("rename($stage", function)
        directory = self.restricted_rename_path()
        python = shutil.which("python3")
        perl = shutil.which("perl")
        outside = self.root / "外部文件"
        outside.write_bytes(b"external")
        for backend in ("perl", "python3"):
            if backend == "perl" and not perl:
                continue
            if backend == "perl":
                wrapper = self.root / "force-unsupported-link.py"
                wrapper.write_text('import os, sys\na = sys.argv[1:]\n'
                                   'a[1] = a[1].replace("link($stage, $output)", "do { $! = EXDEV; 0 }", 1)\n'
                                   f'os.execv({perl!r}, [{perl!r}, *a])\n', encoding="utf-8")
                self.fake_tool("perl", f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
            for scenario in ("regular", "symlink", "missing-symbol", "ENOSYS", "ENOTSUP", "EOPNOTSUPP", "EINVAL", "unsupported-platform", "darwin", "no-python"):
                if scenario == "no-python" and backend != "perl":
                    continue
                with self.subTest(backend=backend, scenario=scenario):
                    stage = self.root / f"源文件-{backend}-{scenario}"
                    target = self.root / f"目标文件-{backend}-{scenario}"
                    stage.write_bytes(b"generated")
                    injection = ""
                    if scenario == "regular":
                        injection = 'with open(output, "xb") as stream: stream.write(b"other-process")\n'
                    elif scenario == "symlink":
                        injection = f'os.symlink({str(outside)!r}, output)\n'
                    elif scenario == "missing-symbol":
                        injection = 'exclusive = None\n'
                    elif scenario in ("ENOSYS", "ENOTSUP", "EOPNOTSUPP", "EINVAL"):
                        injection = f'exclusive = lambda *args: (ctypes.set_errno(errno.{scenario}), -1)[1]\n'
                    code = 'import os, sys\na = sys.argv[1:]\n'
                    code += 'a[1] = a[1].replace("os.link(stage, output)", "raise OSError(errno.EXDEV, \'injected\')", 1)\n'
                    if injection:
                        # 注入在加载内核接口之后，模拟最后一刻出现的目标或不支持的内核。
                        code += f'a[1] = a[1].replace("if exclusive is None:\\n    raise RuntimeError", {injection!r} + "if exclusive is None:\\n    raise RuntimeError", 1)\n'
                    if scenario == "unsupported-platform":
                        code += 'a[1] = a[1].replace("if sys.platform.startswith", "sys.platform = \'unsupported\'\\nif sys.platform.startswith", 1)\n'
                    if scenario == "darwin":
                        # Linux 上结构执行 macOS 分支，核对原生 API 参数及 UTF-8 路径字节。
                        mock = ('sys.platform = "darwin"\n'
                                'class Exclusive:\n'
                                '    def __call__(self, left, right, flag):\n'
                                '        assert left == os.fsencode(stage) and right == os.fsencode(output) and flag == 4\n'
                                '        assert ctypes.get_errno() == 0\n'
                                '        os.link(left, right); os.unlink(left); return 0\n'
                                'class Library: renamex_np = Exclusive()\n'
                                'def library(name, **kwargs):\n'
                                '    assert kwargs == {"use_errno": True}\n'
                                '    if name is None: raise OSError("injected dlopen failure")\n'
                                '    assert name == "/usr/lib/libSystem.B.dylib"\n'
                                '    return Library()\n'
                                'ctypes.CDLL = library\n')
                        code += f'a[1] = a[1].replace("try:\\n    libc =", {mock!r} + "try:\\n    libc =", 1)\n'
                    code += f'os.execv({python!r}, [{python!r}, *a])\n'
                    wrapper = self.root / "exclusive-kernel-wrapper.py"
                    wrapper.write_text(code, encoding="utf-8")
                    self.fake_tool("python3", f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                    if scenario == "no-python":
                        (self.root / "bin/python3").unlink()
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    result = subprocess.run(["bash", "-c", function + '\natomic_create_file "$1" "$2"',
                                             "bash", str(stage), str(target)], env=self.env,
                                            capture_output=True, text=True, encoding="utf-8", timeout=5)
                    self.assertEqual(result.returncode == 0, scenario == "darwin", result.stdout + result.stderr)
                    if scenario == "darwin":
                        self.assertFalse(stage.exists())
                        self.assertEqual(target.read_bytes(), b"generated")
                    else:
                        self.assertEqual(stage.read_bytes(), b"generated")
                        if scenario == "regular":
                            self.assertEqual(target.read_bytes(), b"other-process")
                        elif scenario == "symlink":
                            self.assertEqual(os.readlink(target), str(outside))
                        else:
                            self.assertFalse(target.exists())
                            self.assertIn("禁止覆盖式降级", result.stderr)
                    self.assertEqual(outside.read_bytes(), b"external")
            if backend == "perl":
                (self.root / "bin/perl").unlink()

    def test_atomic_create_only_falls_back_for_unsupported_hardlinks(self):
        source = (self.repo / "build.sh").read_text(encoding="utf-8")
        function = "atomic_create_file() {" + source.split("atomic_create_file() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        outside = self.root / "fallback-link-target"
        outside.write_bytes(b"external")
        for helper, executable in helpers:
            if not executable:
                continue
            for fault in ("EPERM", "ENOTSUP", "EXDEV", "EACCES"):
                if helper == "perl":
                    old, new = 'link($stage, $output)', f'do {{ $! = Errno::{fault}(); 0 }}'
                else:
                    old, new = 'os.link(stage, output)', f'raise OSError(errno.{fault}, "injected link failure")'
                wrapper = self.root / "link-fallback-wrapper.py"
                wrapper.write_text('import os, sys\nargs = sys.argv[1:]\n'
                                   f'args[1] = args[1].replace({old!r}, {new!r}, 1)\n'
                                   f'os.execv({executable!r}, [{executable!r}, *args])\n', encoding="utf-8")
                if helper == "perl":
                    (directory / "python3").symlink_to(shutil.which("python3"))
                self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                for kind in ("missing", "regular", "symlink", "directory"):
                    with self.subTest(helper=helper, errno=fault, target=kind):
                        stage = self.root / f"fallback-stage-{helper}-{fault}-{kind}"
                        target = self.root / f"fallback-output-{helper}-{fault}-{kind}"
                        stage.write_bytes(b"generated")
                        if kind == "regular":
                            target.write_bytes(b"external")
                        elif kind == "symlink":
                            target.symlink_to(outside)
                        elif kind == "directory":
                            target.mkdir()
                        result = subprocess.run(["bash", "-c", function + '\natomic_create_file "$1" "$2"',
                                                 "bash", str(stage), str(target)], env=self.env, capture_output=True,
                                                text=True, encoding="utf-8", timeout=5)
                        success = kind == "missing" and fault != "EACCES"
                        self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)
                        if success:
                            self.assertEqual(target.read_bytes(), b"generated")
                            self.assertFalse(stage.exists())
                        else:
                            self.assertEqual(stage.read_bytes(), b"generated")
                            if kind == "regular":
                                self.assertEqual(target.read_bytes(), b"external")
                            elif kind == "symlink":
                                self.assertEqual(os.readlink(target), str(outside))
                            elif kind == "directory":
                                self.assertEqual(list(target.iterdir()), [])
                            else:
                                self.assertFalse(target.exists())
                        self.assertEqual(outside.read_bytes(), b"external")
                if helper == "perl":
                    (directory / "python3").unlink()
            (self.root / "bin" / helper).unlink()

    def test_build_link_created_before_unlink_failure_is_rolled_back(self):
        self.build()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        target = self.repo / "AGENTS-MAC.md"
        originals = {path: path.read_bytes() for path in self.repo.glob("AGENTS-*.md")}
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n硬链接完成后的异常测试。\n", encoding="utf-8")
        for helper, executable in helpers:
            if not executable:
                continue
            for fault in ("error", "TERM", "group-TERM"):
                with self.subTest(helper=helper, fault=fault):
                    target.unlink()
                    marker = self.root / f"link-created-{helper}-{fault}"
                    code = 'import os, sys\nargs = sys.argv[1:]\n'
                    if helper == "perl":
                        anchor = 'unlink($stage) or die'
                        action = 'die "injected unlink failure\\n";' if fault == "error" else (
                            'kill(15, 0);' if fault == "group-TERM" else 'kill(15, $$);')
                        hook = (f'open(my $m, ">", {self.perl_path(marker)}) or die $!; '
                                'my @s = stat($stage); my @t = stat($output); '
                                'die "missing shared inode" unless $s[0] == $t[0] && $s[1] == $t[1] && $s[3] == 2; '
                                'print $m "linked"; close($m); ' + action + ' ')
                    else:
                        anchor = '        os.unlink(stage)'
                        action = 'raise RuntimeError("injected unlink failure")' if fault == "error" else (
                            'os.killpg(os.getpgrp(), 15)' if fault == "group-TERM" else 'os.kill(os.getpid(), 15)')
                        hook = ('        assert os.stat(stage).st_ino == os.stat(output).st_ino and os.stat(stage).st_nlink == 2\n'
                                f'        with open({str(marker)!r}, "w", encoding="utf-8") as stream: stream.write("linked")\n'
                                '        ' + action + '\n')
                    code += (f'if len(args) >= 4 and {anchor!r} in args[1]:\n'
                             f'    args[1] = args[1].replace({anchor!r}, {hook!r} + {anchor!r}, 1)\n'
                             f'os.execv({executable!r}, [{executable!r}, *args])\n')
                    wrapper = self.root / f"before-unlink-{helper}.py"
                    wrapper.write_text(code, encoding="utf-8")
                    self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    process = self.start_build("linux", "mac")
                    try:
                        stdout, stderr = process.communicate(timeout=10)
                        self.assertNotEqual(process.returncode, 0, stdout + stderr)
                        self.assertEqual(marker.read_text(encoding="utf-8"), "linked")
                        self.assertFalse(target.exists())
                        self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                        for path, content in originals.items():
                            if path != target:
                                self.assertEqual(path.read_bytes(), content)
                        if fault != "error":
                            self.assertEqual(process.returncode, 143, stdout + stderr)
                    finally:
                        self.stop_process(process)
                    target.write_bytes(originals[target])
            (self.root / "bin" / helper).unlink()

    def test_build_failed_unbacked_publish_preserves_concurrent_file(self):
        self.build()
        first, target = self.repo / "AGENTS-LINUX.md", self.repo / "AGENTS-MAC.md"
        original_first = first.read_bytes()
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n并发创建测试。\n", encoding="utf-8")
        tmpdir = self.root / "build-tmp"
        tmpdir.mkdir()
        for fault in ("failure", "TERM", "INT"):
            with self.subTest(fault=fault):
                target.unlink()
                action = 'exit 9' if fault == "failure" else f'kill -{fault} "$PPID"; exit 9'
                self.fake_atomic_mv(before='case "$2" in */.AGENTS-MAC.*) '
                                    'printf "%s" other-process > "$3" || exit $?; '
                                    + action + ' ;; esac\n')
                output = self.build("linux", "mac", ok=False, extra_env={"TMPDIR": str(tmpdir)})
                self.assertIn("发布失败", output)
                self.assertNotIn("已生成", output)
                self.assertNotIn("回滚失败", output)
                self.assertEqual(first.read_bytes(), original_first)
                self.assertEqual(target.read_bytes(), b"other-process")
                self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                self.assertFalse(list(tmpdir.glob("agents-build.*")))

    def test_build_rollback_preserves_modified_unbacked_output(self):
        self.build()
        first, second = self.repo / "AGENTS-LINUX.md", self.repo / "AGENTS-MAC.md"
        original_second = second.read_bytes()
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n回滚内容归属测试。\n", encoding="utf-8")
        for kind in ("regular", "symlink"):
            with self.subTest(kind=kind):
                first.unlink()
                tmpdir = self.root / ("build-tmp-" + kind)
                tmpdir.mkdir()
                outside = self.root / "concurrent-link-target"
                if kind == "regular":
                    action = f'printf "%s" other-process > {shlex.quote(str(first))}'
                else:
                    # 链接指向字节相同的产物也不能被当作本次生成的普通文件删除。
                    action = (f'cp {shlex.quote(str(first))} {shlex.quote(str(outside))} && '
                              f'rm -f {shlex.quote(str(first))} && '
                              f'ln -s {shlex.quote(str(outside))} {shlex.quote(str(first))}')
                self.fake_atomic_mv(before='case "$2" in */.AGENTS-MAC.*) ' + action + '; exit 9 ;; esac\n')
                output = self.build("linux", "mac", ok=False, extra_env={"TMPDIR": str(tmpdir)})
                self.assertIn("回滚新产物已被其他进程修改，未删除", output)
                self.assertIn("保留渲染暂存目录", output)
                self.assertNotIn("已生成", output)
                if kind == "regular":
                    self.assertEqual(first.read_bytes(), b"other-process")
                else:
                    self.assertTrue(first.is_symlink())
                    self.assertEqual(first.read_bytes(), outside.read_bytes())
                self.assertEqual(second.read_bytes(), original_second)
                self.assertTrue(list(tmpdir.glob("agents-build.*")))

    def test_build_completed_rename_then_child_term_rolls_back(self):
        self.build()
        originals = {p: p.read_bytes() for p in self.repo.glob("AGENTS-*.md")}
        first = self.repo / "AGENTS-LINUX.md"
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n子进程信号回滚测试。\n", encoding="utf-8")
        for group in (False, True):
            for missing in (False, True):
                with self.subTest(process_group=group, missing=missing):
                    if missing:
                        first.unlink()
                    tmpdir = self.root / f"child-term-{group}-{missing}"
                    tmpdir.mkdir()
                    action = 'kill -TERM 0' if group else 'kill -TERM "$$"'
                    self.fake_atomic_mv(after='case "$2" in */.AGENTS-LINUX.*) ' + action + ' ;; esac\n')
                    result = subprocess.run(["bash", str(self.repo / "build.sh"), "linux", "mac"],
                                            env=dict(self.env, TMPDIR=str(tmpdir)), capture_output=True,
                                            timeout=15, start_new_session=True)
                    self.assertEqual(result.returncode, 143, result.stderr)
                    self.assertNotIn("已生成".encode("utf-8"), result.stdout)
                    for path, content in originals.items():
                        if path == first and missing:
                            self.assertFalse(path.exists())
                        else:
                            self.assertEqual(path.read_bytes(), content)
                    self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                    self.assertFalse(list(tmpdir.glob("agents-build.*")))
                    if missing:
                        first.write_bytes(originals[first])

    def test_build_rollback_preserves_replaced_inodes_and_backed_modifications(self):
        self.build()
        first, second = self.repo / "AGENTS-LINUX.md", self.repo / "AGENTS-MAC.md"
        original_first, original_second = first.read_bytes(), second.read_bytes()
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n回滚文件身份测试。\n", encoding="utf-8")
        mv = shlex.quote(shutil.which("mv"))
        for backed in (False, True):
            for mutation in ("same-bytes-new-inode", "modified-in-place", "permissions"):
                with self.subTest(backed=backed, mutation=mutation):
                    first.unlink(missing_ok=True)
                    if backed:
                        first.write_bytes(original_first)
                        first.chmod(0o644)
                    tmpdir = self.root / f"identity-{backed}-{mutation}"
                    tmpdir.mkdir()
                    marker, snapshot, substitute = (tmpdir / name for name in ("inode", "snapshot", "substitute"))
                    quoted = shlex.quote(str(first))
                    if mutation == "same-bytes-new-inode":
                        change = f'cp {quoted} {shlex.quote(str(substitute))} && {mv} -f {shlex.quote(str(substitute))} {quoted}'
                    elif mutation == "permissions":
                        change = f'chmod 400 {quoted}'
                    else:
                        change = f'printf "%s" other-process > {quoted}'
                    self.fake_atomic_mv(before='case "$2" in */.AGENTS-MAC.*) '
                                        f'ls -i {quoted} > {shlex.quote(str(marker))} && '
                                        f'cp {quoted} {shlex.quote(str(snapshot))} && '
                                        + change + '; exit 9 ;; esac\n')
                    output = self.build("linux", "mac", ok=False, extra_env={"TMPDIR": str(tmpdir)})
                    self.assertIn("保留渲染暂存目录", output)
                    self.assertNotIn("已生成", output)
                    if backed:
                        self.assertIn("未覆盖并发文件", output)
                        self.assertIn(original_first, [p.read_bytes() for p in self.repo.glob(".AGENTS-backup.*")])
                        self.assertRegex(output, rf"保留备份：{re.escape(str(self.repo))}/\.AGENTS-backup\.[^ \n]+ -> {re.escape(str(first))}")
                    else:
                        self.assertIn("未删除", output)
                    inode = int(marker.read_text(encoding="utf-8").split()[0])
                    if mutation == "same-bytes-new-inode":
                        self.assertNotEqual(first.stat().st_ino, inode)
                        self.assertEqual(first.read_bytes(), snapshot.read_bytes())
                    else:
                        self.assertEqual(first.stat().st_ino, inode)
                        self.assertEqual(first.read_bytes(), snapshot.read_bytes() if mutation == "permissions" else b"other-process")
                        if mutation == "permissions": self.assertEqual(stat.S_IMODE(first.stat().st_mode), 0o400)
                    self.assertEqual(second.read_bytes(), original_second)
                    self.assertTrue(list(tmpdir.glob("agents-build.*")))
                    self.assertFalse((self.repo / ".AGENTS-build.lock").exists())

    def test_build_signals_roll_back_published_outputs(self):
        self.build()
        originals = {p: p.read_bytes() for p in self.repo.glob("AGENTS-*.md")}
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n信号回滚测试。\n", encoding="utf-8")
        for signal_name in ("TERM", "INT"):
            for missing_first in (False, True):
                first = self.repo / "AGENTS-LINUX.md"
                if missing_first:
                    first.unlink()
                self.fake_atomic_mv(after=f'case "$2" in */.AGENTS-LINUX.*) kill -{signal_name} "$PPID" ;; esac\n')
                self.build("linux", "mac", ok=False)
                for path, data in originals.items():
                    if path == first and missing_first:
                        self.assertFalse(path.exists())
                    else:
                        self.assertEqual(path.read_bytes(), data)
                if missing_first:
                    first.write_bytes(originals[first])
                self.assertFalse(list(self.repo.glob(".AGENTS-*")))

    def test_build_preparation_and_safe_backup_never_block_on_fifo(self):
        self.build()
        original_script = (self.repo / "build.sh").read_text(encoding="utf-8")
        target = self.repo / "AGENTS-LINUX.md"
        original = target.read_bytes()
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n非阻塞备份测试。\n", encoding="utf-8")
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        for helper, executable in helpers:
            if not executable: continue
            for phase in ("preparation", "backup"):
                with self.subTest(helper=helper, phase=phase):
                    target.unlink(missing_ok=True)
                    target.write_bytes(original)
                    marker = self.root / f"fifo-{helper}-{phase}"
                    wrapper = self.root / "fifo-backup-wrapper.py"
                    wrapper.write_text('import os, sys\na=sys.argv[1:]\n'
                                       f'if len(a)>3 and a[2]==("prepare" if {phase!r}=="preparation" else "backup"):\n'
                                       f'    os.unlink({str(target)!r}); os.mkfifo({str(target)!r})\n'
                                       f'    with open({str(marker)!r}, "w", encoding="utf-8"): pass\n'
                                       f'os.execv({executable!r}, [{executable!r}, *a])\n', encoding="utf-8")
                    self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    output = self.build("linux", ok=False)
                    self.assertTrue(marker.exists(), output)
                    self.assertTrue(stat.S_ISFIFO(target.lstat().st_mode))
                    self.assertNotIn("已生成", output)
                    self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                    (self.root / "bin/mktemp").unlink(missing_ok=True)
            (self.root / "bin" / helper).unlink()
        self.assertEqual((self.repo / "build.sh").read_text(encoding="utf-8"), original_script)

    def test_build_unchanged_hash_comparison_checks_live_state_last(self):
        self.build()
        target = self.repo / "AGENTS-LINUX.md"
        original = target.read_bytes()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        for helper, executable in helpers:
            if not executable: continue
            for check_only in (False, True):
                with self.subTest(helper=helper, check_only=check_only):
                    target.unlink(missing_ok=True)
                    target.write_bytes(original)
                    marker = self.root / f"hash-final-fifo-{helper}-{check_only}"
                    wrapper = self.root / "hash-final-fifo.py"
                    wrapper.write_text('import os, subprocess, sys\na=sys.argv[1:]\n'
                                       'if len(a)>3 and a[2]=="state" and a[3].endswith("/linux.md"):\n'
                                       f'    result=subprocess.run([{executable!r}, *a], capture_output=True)\n'
                                       f'    os.unlink({str(target)!r}); os.mkfifo({str(target)!r})\n'
                                       f'    with open({str(marker)!r}, "w", encoding="utf-8"): pass\n'
                                       '    sys.stdout.buffer.write(result.stdout); sys.stderr.buffer.write(result.stderr)\n'
                                       '    sys.exit(result.returncode)\n'
                                       f'os.execv({executable!r}, [{executable!r}, *a])\n', encoding="utf-8")
                    self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    output = self.build(*(["--check"] if check_only else []), "linux", ok=False)
                    self.assertTrue(marker.exists(), output)
                    self.assertTrue(stat.S_ISFIFO(target.lstat().st_mode))
                    self.assertNotIn("无变化", output)
                    self.assertFalse(list(self.repo.glob(".AGENTS-*")))
            (self.root / "bin" / helper).unlink()

    def test_owned_restore_invalid_backups_are_consistently_mismatches(self):
        source = (self.repo / "build.sh").read_text(encoding="utf-8")
        owned = "owned_file() {" + source.split("owned_file() {", 1)[1].split("\nbuild_file_state()", 1)[0]
        state_function = "build_file_state() {" + source.split("\nbuild_file_state() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
        directory = self.restricted_rename_path()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        target, rendered, backup = (self.root / name for name in ("owned-output", "owned-rendered", "owned-backup"))
        target.write_bytes(b"new-content\n")
        rendered.write_bytes(target.read_bytes())

        def run(code, *args):
            return subprocess.run(["bash", "-c", owned + "\n" + state_function + "\n" + code, "bash", *map(str, args)],
                                  env=self.env, capture_output=True, text=True, encoding="utf-8", timeout=5)

        for helper, executable in helpers:
            if not executable: continue
            tool = directory / helper
            tool.symlink_to(executable)
            for kind in ("missing", "directory", "fifo", "content", "permissions", "symlink"):
                with self.subTest(helper=helper, kind=kind):
                    backup.write_bytes(b"old-content\n")
                    backup.chmod(0o644)
                    expected = run('build_file_state state "$1"', backup)
                    self.assertEqual(expected.returncode, 0, expected.stderr)
                    backup.unlink()
                    if kind == "directory": backup.mkdir()
                    elif kind == "fifo": os.mkfifo(backup)
                    elif kind == "content": backup.write_bytes(b"wrong-content\n")
                    elif kind == "permissions": backup.write_bytes(b"old-content\n"); backup.chmod(0o400)
                    elif kind == "symlink": backup.symlink_to(rendered)
                    identity = run('owned_file identity "$1"', target)
                    result = run('owned_file restore "$@"', target, identity.stdout, rendered, backup, expected.stdout)
                    self.assertEqual(result.returncode, 10, result.stderr)
                    self.assertIn("核验失败", result.stderr)
                    self.assertNotIn("恢复失败", result.stderr)
                    self.assertEqual(target.read_bytes(), rendered.read_bytes())
                    if backup.is_dir(): backup.rmdir()
                    else: backup.unlink(missing_ok=True)
            # 只有核验通过后实际 rename 的失败才归为 20。
            backup.write_bytes(b"old-content\n")
            expected = run('build_file_state state "$1"', backup).stdout
            identity = run('owned_file identity "$1"', target).stdout
            failed_owned = (owned.replace('rename($backup, $path)', 'do { $! = 13; 0 }') if helper == "perl" else
                            owned.replace('        os.replace(sys.argv[5], path)', '        raise PermissionError("injected rename failure")'))
            result = subprocess.run(["bash", "-c", failed_owned + '\nowned_file restore "$@"', "bash",
                                     str(target), identity, str(rendered), str(backup), expected], env=self.env,
                                    capture_output=True, text=True, encoding="utf-8", timeout=5)
            self.assertEqual(result.returncode, 20, result.stderr)
            self.assertIn("恢复失败", result.stderr)
            backup.unlink()
            tool.unlink()

    def test_symlink_backup_exclusive_creation_preserves_collision_objects(self):
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        directory = self.restricted_rename_path()
        for helper, executable in helpers:
            if not executable: continue
            for kind in ("file", "directory"):
                with self.subTest(helper=helper, kind=kind):
                    codex = self.root / f"exclusive-{helper}-{kind}"
                    codex.mkdir()
                    target = codex / "AGENTS.md"
                    target.symlink_to(self.repo / "AGENTS-LINUX.md")
                    marker = self.root / f"collision-{helper}-{kind}"
                    self.env["BACKUP_COLLISION_MARKER"] = str(marker)
                    self.env["BACKUP_COLLISION_KIND"] = kind
                    wrapper = self.root / "exclusive-backup-wrapper.py"
                    perl_injection = ('if ($_ == 1) { '
                                      'if ($ENV{BACKUP_COLLISION_KIND} eq "directory") { mkdir($candidate) or die $!; } '
                                      'else { open(my $c, ">", $candidate) or die $!; print {$c} "foreign-object"; close($c); } '
                                      'open(my $m, ">", $ENV{BACKUP_COLLISION_MARKER}) or die $!; print {$m} $candidate; close($m); }\n'
                                      '          if (symlink($link, $candidate))')
                    python_injection = ('    if attempt == 0:\n'
                                        '        if os.environ["BACKUP_COLLISION_KIND"] == "directory": os.mkdir(candidate)\n'
                                        '        else:\n'
                                        '            with open(candidate, "wb") as collision: collision.write(b"foreign-object")\n'
                                        '        with open(os.environ["BACKUP_COLLISION_MARKER"], "w", encoding="utf-8") as marker: marker.write(candidate)\n'
                                        '    try:\n        os.symlink(link, candidate)')
                    wrapper.write_text('import os, sys\na=sys.argv[1:]\n'
                                       'if len(a)>1:\n'
                                       f'    a[1]=a[1].replace("if (symlink($link, $candidate))", {perl_injection!r})\n'
                                       f'    a[1]=a[1].replace("    try:\\n        os.symlink(link, candidate)", {python_injection!r})\n'
                                       f'os.execv({executable!r}, [{executable!r}, *a])\n', encoding="utf-8")
                    self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    self.deploy("--no-git-pull", "--no-dev-link", "--no-env-file", "--codex-home", str(codex))
                    collision = Path(marker.read_text(encoding="utf-8"))
                    if kind == "file": self.assertEqual(collision.read_bytes(), b"foreign-object")
                    else: self.assertEqual(list(collision.iterdir()), [])
                    self.assertFalse(target.is_symlink())
                    backups = list(codex.glob("AGENTS.md.bak-*"))
                    self.assertEqual(len(backups), 2)
                    self.assertEqual(sum(path.is_symlink() for path in backups), 1)
                    self.assertFalse(list(codex.glob(".AGENTS.md.*")))
            (self.root / "bin" / helper).unlink()

    def test_no_interpreter_symlink_backup_is_exclusive(self):
        mv = shutil.which("gmv") or shutil.which("mv")
        if b"-T" not in subprocess.run([mv, "--help"], capture_output=True).stdout:
            self.skipTest("本机没有 GNU mv -T")
        directory = self.restricted_rename_path()
        (directory / "mv").write_text('#!/bin/sh\nif [ "$1" = --help ]; then printf "%s\\n" -T; exit 0; fi\n'
                                      f'exec {shlex.quote(mv)} "$@"\n', encoding="utf-8")
        ln = shlex.quote(shutil.which("gln") or shutil.which("ln"))
        for kind in ("file", "directory"):
            codex = self.root / ("exclusive-no-interpreter-" + kind)
            codex.mkdir()
            target = codex / "AGENTS.md"
            target.symlink_to(self.repo / "AGENTS-LINUX.md")
            marker = self.root / ("no-interpreter-collision-" + kind)
            action = 'mkdir "$destination"' if kind == "directory" else 'printf foreign-object > "$destination"'
            self.fake_tool("ln", f'if [ "$1" = -sT ] && [ ! -e {shlex.quote(str(marker))} ]; then '
                           'destination="$3"; [ "$2" != -- ] || destination="$4"; '
                           + action + f'; printf "%s" "$destination" > {shlex.quote(str(marker))}; fi\n'
                           f'exec {ln} "$@"\n')
            self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
            self.deploy("--no-git-pull", "--no-dev-link", "--no-env-file", "--codex-home", str(codex))
            collision = Path(marker.read_text(encoding="utf-8"))
            if kind == "file": self.assertEqual(collision.read_bytes(), b"foreign-object")
            else: self.assertEqual(list(collision.iterdir()), [])
            self.assertEqual(len(list(codex.glob("AGENTS.md.bak-*"))), 2)
            self.assertFalse(target.is_symlink())

    def test_fallback_final_metadata_check_follows_hash_and_cleanup(self):
        mv = shutil.which("gmv") or shutil.which("mv")
        if b"-T" not in subprocess.run([mv, "--help"], capture_output=True).stdout:
            self.skipTest("本机没有 GNU mv -T")
        directory = self.restricted_rename_path()
        (directory / "mv").write_text('#!/bin/sh\nif [ "$1" = --help ]; then printf "%s\\n" -T; exit 0; fi\n'
                                      f'exec {shlex.quote(mv)} "$@"\n', encoding="utf-8")
        self.codex.mkdir()
        hash_tool = "sha256sum" if shutil.which("sha256sum") else "cksum"
        for phase in (hash_tool, "stat"):
            with self.subTest(phase=phase):
                self.target.write_bytes(b"keep\n")
                old_inode = self.target.stat().st_ino
                marker = self.root / ("hash-race-marker-" + phase)
                substitute = self.root / "hash-race-substitute"
                action = (f'if [ ! -e {shlex.quote(str(marker))} ]; then '
                          f'cp -p {shlex.quote(str(self.target))} {shlex.quote(str(substitute))} && '
                          f'{shlex.quote(mv)} -f {shlex.quote(str(substitute))} {shlex.quote(str(self.target))}; '
                          f'printf changed > {shlex.quote(str(marker))}; fi\n')
                real_tool = shlex.quote(shutil.which(phase))
                if phase == "stat":
                    ready = self.root / "final-stat-ready"
                    self.fake_tool(hash_tool, f'{shlex.quote(shutil.which(hash_tool))} "$@" || exit $?\nprintf ready > {shlex.quote(str(ready))}\n')
                    action = f'if [ -e {shlex.quote(str(ready))} ]; then ' + action + 'fi\n' 
                if phase == "stat":
                    # 只在目标路径的最终 stat 前切换，描述符 stat 不受干扰。
                    action = 'for candidate in "$@"; do :; done\n' + f'if [ "$candidate" = {shlex.quote(str(self.target))} ]; then ' + action + 'fi\n'
                    self.fake_tool(phase, action + f'exec {real_tool} "$@"\n')
                else: self.fake_tool(phase, f'{real_tool} "$@" || exit $?\n' + action)
                self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                output = self.deploy("--no-git-pull", "--no-dev-link", "--no-env-file", ok=False)
                self.assertTrue(marker.exists(), output)
                self.assertNotEqual(self.target.stat().st_ino, old_inode)
                self.assertEqual(self.target.read_bytes(), b"keep\n")
                self.assertIn("并发修改", output)
                self.assertFalse(list(self.codex.glob(".AGENTS.md.*")))
                (self.root / "bin" / phase).unlink()
                if phase == "stat": (self.root / "bin" / hash_tool).unlink()

    def test_build_backup_registration_rejects_corrupted_copy(self):
        self.build()
        originals = {path: path.read_bytes() for path in self.repo.glob("AGENTS-*.md")}
        target = self.repo / "AGENTS-LINUX.md"
        source = self.root / "old-output-source"
        source.write_bytes(originals[target])
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n备份登记前核验测试。\n", encoding="utf-8")
        directory = self.restricted_rename_path()
        staging = self.root / "registration-tmp"
        staging.mkdir()
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        for helper, executable in helpers:
            if not executable: continue
            for original_kind, mutation in (("file", "content"), ("file", "mode"), ("file", "mtime"), ("file", "symlink"), ("symlink", "symlink")):
                with self.subTest(helper=helper, original_kind=original_kind, mutation=mutation):
                    target.unlink()
                    if original_kind == "file": target.write_bytes(originals[target]); target.chmod(0o644)
                    else: target.symlink_to(source)
                    marker = self.root / f"registered-corruption-{helper}-{original_kind}-{mutation}"
                    self.env["REGISTRATION_MARKER"] = str(marker)
                    if helper == "perl":
                        change = ('open(my $bad, ">", $src) or die $!; print {$bad} "wrong-backup"; close($bad);' if mutation == "content" else
                                  ('chmod(0600, $src) or die $!;' if mutation == "mode" else ('Time::HiRes::utime(1, 1, $src) or die $!;' if mutation == "mtime" else
                                   'unlink($src) or die $!; symlink("wrong-link", $src) or die $!;')))
                        needle = '          my $backup_state = state($src);'
                        replacement = change + '\nopen(my $marker, ">", $ENV{REGISTRATION_MARKER}) or die $!; close($marker);\n' + needle
                    else:
                        change = ('with open(src, "wb") as bad: bad.write(b"wrong-backup")' if mutation == "content" else
                                  ('os.chmod(src, 0o600)' if mutation == "mode" else ('os.utime(src, ns=(1, 1))' if mutation == "mtime" else
                                   'os.unlink(src); os.symlink("wrong-link", src)')))
                        needle = '        backup_state = state(src)'
                        replacement = '        ' + change + '\n        with open(os.environ["REGISTRATION_MARKER"], "w", encoding="utf-8"): pass\n' + needle
                    wrapper = self.root / "registration-wrapper.py"
                    wrapper.write_text('import os, sys\na=sys.argv[1:]\n'
                                       f'if len(a)>2 and a[2]=="backup": a[1]=a[1].replace({needle!r}, {replacement!r}, 1)\n'
                                       f'os.execv({executable!r}, [{executable!r}, *a])\n', encoding="utf-8")
                    self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    output = self.build("linux", "mac", ok=False, extra_env={"TMPDIR": str(staging)})
                    self.assertTrue(marker.exists(), output)
                    self.assertIn("备份文件校验失败", output)
                    self.assertNotIn("已生成", output)
                    for path, content in originals.items(): self.assertEqual(path.read_bytes(), content)
                    self.assertEqual(target.is_symlink(), original_kind == "symlink")
                    remaining = list(self.repo.glob(".AGENTS-*"))
                    self.assertEqual(len(remaining), 1)
                    if mutation == "symlink": self.assertEqual(os.readlink(remaining[0]), "wrong-link")
                    remaining[0].unlink()
                    self.assertEqual(list(staging.iterdir()), [])
            (self.root / "bin" / helper).unlink()

    def test_symlink_backup_rejects_drift_from_rendered_target(self):
        script = self.repo / "deploy-agents.sh"
        original = script.read_text(encoding="utf-8")
        directory = self.restricted_rename_path()
        mv = shutil.which("gmv") or shutil.which("mv")
        has_gnu = b"-T" in subprocess.run([mv, "--help"], capture_output=True).stdout
        if has_gnu:
            (directory / "mv").write_text('#!/bin/sh\nif [ "$1" = --help ]; then printf "%s\\n" -T; exit 0; fi\n'
                                          f'exec {shlex.quote(mv)} "$@"\n', encoding="utf-8")
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")]
        if has_gnu: helpers.append(("none", None))
        first, second = self.repo / self.default_profile, self.repo / "alternate-profile.md"
        second.write_bytes(b"# alternate\n")
        self.env.update(BACKUP_FIRST=str(first), BACKUP_SECOND=str(second))
        for helper, executable in helpers:
            if helper != "none" and not executable: continue
            for aba in (False, True, "trailing-lf"):
                with self.subTest(helper=helper, aba=aba):
                    codex = self.root / f"rendered-link-{helper}-{aba}"
                    codex.mkdir()
                    target = codex / "AGENTS.md"
                    target.symlink_to(first)
                    drifting = str(first) + "\n" if aba == "trailing-lf" else str(second)
                    self.env["BACKUP_SECOND"] = drifting
                    return_to_first = aba is True
                    modified = original
                    if helper == "perl":
                        needle = 'my $actual = readlink($path);'
                        replacement = ('unlink($path); symlink($ENV{BACKUP_SECOND}, $path) or die $!; ' + needle +
                                       (' unlink($path); symlink($ENV{BACKUP_FIRST}, $path) or die $!;' if return_to_first else ''))
                    elif helper == "python3":
                        needle = 'actual = os.fsencode(os.readlink(path))'
                        replacement = ('os.unlink(path); os.symlink(os.environ["BACKUP_SECOND"], path)\n' + needle +
                                       ('\nos.unlink(path); os.symlink(os.environ["BACKUP_FIRST"], path)' if return_to_first else ''))
                    else:
                        needle = '      raw_actual="$(readlink "$AGENTS_TARGET" && printf x)" || exit 1'
                        replacement = ('      rm -f "$AGENTS_TARGET"; ln -sT -- "$BACKUP_SECOND" "$AGENTS_TARGET"\n' + needle +
                                       ('\n      rm -f "$AGENTS_TARGET"; ln -sT -- "$BACKUP_FIRST" "$AGENTS_TARGET"' if return_to_first else ''))
                    self.assertIn(needle, modified)
                    script.write_text(modified.replace(needle, replacement, 1), encoding="utf-8")
                    if executable:
                        (directory / helper).symlink_to(executable)
                    self.env["PATH"] = str(directory)
                    output = self.deploy("--no-git-pull", "--no-dev-link", "--no-env-file", "--codex-home", str(codex), ok=False)
                    self.assertIn("偏离渲染基准", output)
                    self.assertNotIn("已更新", output)
                    self.assertEqual(os.readlink(target), (str(first) if return_to_first else drifting))
                    self.assertFalse(list(codex.glob("AGENTS.md.bak-*")))
                    self.assertFalse(list(codex.glob(".AGENTS.md.*")))
                    if executable: (directory / helper).unlink()
        script.write_text(original, encoding="utf-8")

    def test_gnu_symlink_backup_accepts_leading_dash_target(self):
        mv = shutil.which("gmv") or shutil.which("mv")
        if b"-T" not in subprocess.run([mv, "--help"], capture_output=True).stdout:
            self.skipTest("本机没有 GNU mv -T")
        directory = self.restricted_rename_path()
        (directory / "mv").write_text('#!/bin/sh\nif [ "$1" = --help ]; then printf "%s\\n" -T; exit 0; fi\n'
                                      f'exec {shlex.quote(mv)} "$@"\n', encoding="utf-8")
        source = self.repo / "-profile.md"
        source.write_bytes(b"# old dash profile\n")
        target = self.repo / "AGENTS.md"
        target.symlink_to("-profile.md")
        self.env["PATH"] = str(directory)
        self.deploy("--no-git-pull", "--no-dev-link", "--no-env-file", "--codex-home", str(self.repo))
        self.assertFalse(target.is_symlink())
        backups = list(self.repo.glob("AGENTS.md.bak-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(os.readlink(backups[0]), "-profile.md")
        self.assertEqual(source.read_bytes(), b"# old dash profile\n")
        self.assertFalse(list(self.repo.glob(".AGENTS.md.*")))

    def test_fallback_state_tool_order_and_final_stat_race(self):
        source = (self.repo / "deploy-agents.sh").read_text(encoding="utf-8")
        function = "fallback_target_state() {" + source.split("fallback_target_state() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
        directory = self.restricted_rename_path()
        tools = {name: shutil.which("g" + name) or shutil.which(name) for name in ("stat", "dd", "rm")}
        hash_name = "sha256sum" if shutil.which("sha256sum") else "cksum"
        tools[hash_name] = shutil.which(hash_name)
        # stat -c/dd iflag 是 GNU 兜底的明确前提；没有时不冒充平台实测。
        if subprocess.run([tools["stat"], "-c", "%F", str(self.root)], capture_output=True).returncode:
            self.skipTest("本机没有 GNU stat -c")
        target, log, ready = (self.root / name for name in ("ordered-target", "ordered-tools", "ordered-ready"))
        staging = self.root / "ordered-tmp"
        staging.mkdir()
        for phase in ("normal", "final-stat"):
            with self.subTest(phase=phase):
                target.write_bytes(b"keep\n")
                log.write_bytes(b"")
                ready.unlink(missing_ok=True)
                substitute = self.root / "ordered-substitute"
                substitute.write_bytes(target.read_bytes())
                for name, real in tools.items():
                    label = "hash" if name == hash_name else name
                    body = f'printf "%s\\n" {label} >> {shlex.quote(str(log))}\n'
                    if name == "stat" and phase == "final-stat":
                        body += (f'if [ -e {shlex.quote(str(ready))} ]; then '
                                 f'{shlex.quote(sys.executable)} -c \'import os,sys;os.replace(sys.argv[1],sys.argv[2])\' '
                                 f'{shlex.quote(str(substitute))} {shlex.quote(str(target))}; fi\n')
                    body += f'{shlex.quote(real)} "$@" || exit $?\n'
                    if name == hash_name: body += f'printf ready > {shlex.quote(str(ready))}\n'
                    self.fake_tool(name, body)
                env = dict(self.env, PATH=str(self.root / "bin") + ":" + str(directory), TMPDIR=str(staging))
                result = subprocess.run(["bash", "-c", 'warn() { printf "%s\\n" "$*" >&2; };\n' + function +
                                         '\nstate="$(fallback_target_state "$1")" || exit $?; printf "%s" "$state"', "bash", str(target)],
                                        env=env, capture_output=True, text=True, encoding="utf-8", timeout=5)
                self.assertEqual(result.returncode == 0, phase == "normal", result.stderr)
                calls = log.read_text(encoding="utf-8").splitlines()
                self.assertEqual(calls[0], "stat")
                self.assertEqual(calls[-1], "stat")
                # dd 与摘要通过管道并行启动；两者都结束后才允许最终 stat。
                self.assertCountEqual(calls[1:-1], ["dd", "hash"])
                if phase == "normal": self.assertTrue(result.stdout.startswith("fallback-file:"))
                else: self.assertIn("并发修改", result.stderr)
                self.assertEqual(list(staging.iterdir()), [])

    def test_build_backup_metadata_uses_owned_descriptor(self):
        self.build()
        target = self.repo / "AGENTS-LINUX.md"
        original = target.read_bytes()
        target.chmod(0o644)
        outside, held = self.root / "backup-outside", self.root / "held-backup"
        outside.write_bytes(b"outside-owned-data")
        outside.chmod(0o600)
        os.utime(outside, ns=(1000000000, 1000000000))
        expected_stat = outside.stat()
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n备份描述符元数据测试。\n", encoding="utf-8")
        directory = self.restricted_rename_path()
        self.env.update(BACKUP_OUTSIDE=str(outside), BACKUP_HELD=str(held))
        for helper, executable in ((name, shutil.which(name)) for name in ("perl", "python3")):
            if not executable: continue
            with self.subTest(helper=helper):
                if helper == "perl":
                    needle = 'chmod($opened[2] & 07777, $out)'
                    replacement = ('do { rename($src, $ENV{BACKUP_HELD}) or die $!; '
                                   'symlink($ENV{BACKUP_OUTSIDE}, $src) or die $!; ' + needle + ' }')
                else:
                    needle = '            os.chmod(out.fileno(), stat.S_IMODE(opened.st_mode))'
                    replacement = ('            os.rename(src, os.environ["BACKUP_HELD"])\n'
                                   '            os.symlink(os.environ["BACKUP_OUTSIDE"], src)\n' + needle)
                wrapper = self.root / "backup-fd-metadata.py"
                wrapper.write_text('import os, sys\na=sys.argv[1:]\n'
                                   f'if len(a)>2 and a[2]=="backup": a[1]=a[1].replace({needle!r}, {replacement!r}, 1)\n'
                                   f'os.execv({executable!r}, [{executable!r}, *a])\n', encoding="utf-8")
                self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                output = self.build("linux", ok=False)
                self.assertIn("备份文件校验失败", output)
                self.assertEqual(target.read_bytes(), original)
                self.assertEqual(outside.read_bytes(), b"outside-owned-data")
                self.assertEqual(stat.S_IMODE(outside.stat().st_mode), 0o600)
                self.assertEqual(outside.stat().st_mtime_ns, expected_stat.st_mtime_ns)
                self.assertEqual(stat.S_IMODE(held.stat().st_mode), 0o644)
                self.assertLessEqual(abs(held.stat().st_mtime - target.stat().st_mtime), 1e-6)
                candidates = list(self.repo.glob(".AGENTS-backup.*"))
                self.assertEqual(len(candidates), 1)
                self.assertEqual(os.readlink(candidates[0]), str(outside))
                candidates[0].unlink(); held.unlink()
            (self.root / "bin" / helper).unlink()

    def test_build_backup_exclusive_collision_keeps_foreign_objects(self):
        self.build()
        target = self.repo / "AGENTS-LINUX.md"
        source = self.root / "old-link-source"
        source.write_bytes(target.read_bytes())
        target.unlink(); target.symlink_to(source)
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n备份碰撞测试。\n", encoding="utf-8")
        directory = self.restricted_rename_path()
        collision = self.repo / ".AGENTS-backup.collision"
        self.env["BACKUP_COLLISION"] = str(collision)
        for helper, executable in ((name, shutil.which(name)) for name in ("perl", "python3")):
            if not executable: continue
            for kind in ("file", "directory"):
                with self.subTest(helper=helper, kind=kind):
                    if kind == "file": collision.write_bytes(b"foreign-object")
                    else: collision.mkdir(); (collision / "keep").write_bytes(b"foreign-object")
                    before = collision.lstat().st_ino
                    if helper == "perl":
                        needle = '$src = $prefix . "." . $$ . "." . int(rand(1000000000));'
                        replacement = '$src = $ENV{BACKUP_COLLISION};'
                    else:
                        needle = 'src = prefix + "." + str(os.getpid()) + "." + secrets.token_hex(8)'
                        replacement = 'src = os.environ["BACKUP_COLLISION"]'
                    wrapper = self.root / "backup-collision.py"
                    wrapper.write_text('import os, sys\na=sys.argv[1:]\n'
                                       f'if len(a)>2 and a[2]=="backup": a[1]=a[1].replace({needle!r}, {replacement!r}, 1)\n'
                                       f'os.execv({executable!r}, [{executable!r}, *a])\n', encoding="utf-8")
                    self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    self.build("linux", ok=False)
                    self.assertEqual(collision.lstat().st_ino, before)
                    self.assertEqual((collision if kind == "file" else collision / "keep").read_bytes(), b"foreign-object")
                    self.assertEqual(os.readlink(target), str(source))
                    if kind == "file": collision.unlink()
                    else: (collision / "keep").unlink(); collision.rmdir()
                    self.assertFalse(list(self.repo.glob(".AGENTS-*")))
            (self.root / "bin" / helper).unlink()

    def test_build_cleanup_preserves_replaced_stage_and_backup(self):
        self.build()
        originals = {path: path.read_bytes() for path in self.repo.glob("AGENTS-*.md")}
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n清理归属测试。\n", encoding="utf-8")
        directory = self.restricted_rename_path()
        outside, held, marker = (self.root / name for name in ("cleanup-outside", "cleanup-held", "cleanup-marker"))
        outside.write_bytes(b"outside")
        for helper, executable in ((name, shutil.which(name)) for name in ("perl", "python3")):
            if not executable: continue
            (directory / helper).symlink_to(executable)
            for artifact in ("stage", "backup"):
                for kind in ("file", "symlink"):
                    with self.subTest(helper=helper, artifact=artifact, kind=kind):
                        selection = 'changed="$2"' if artifact == "stage" else (
                            f'for changed in {shlex.quote(str(self.repo))}/.AGENTS-backup.*; do break; done')
                        action = ('printf foreign-object > "$changed"' if kind == "file" else
                                  f'ln -s {shlex.quote(str(outside))} "$changed"')
                        self.fake_atomic_mv(before='case "$2" in */.AGENTS-LINUX.*) ' + selection + '; '
                                            f'{shlex.quote(shutil.which("mv"))} -f "$changed" {shlex.quote(str(held))}; ' + action + '; '
                                            f'printf "%s" "$changed" > {shlex.quote(str(marker))}; exit 9 ;; esac\n')
                        self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                        output = self.build("linux", "mac", ok=False)
                        changed = Path(marker.read_text(encoding="utf-8"))
                        self.assertIn("未删除", output)
                        self.assertIn(str(changed), output)
                        if kind == "file": self.assertEqual(changed.read_bytes(), b"foreign-object")
                        else: self.assertEqual(os.readlink(changed), str(outside))
                        for path, content in originals.items(): self.assertEqual(path.read_bytes(), content)
                        self.assertEqual(list(self.repo.glob(".AGENTS-*")), [changed])
                        changed.unlink(); held.unlink()
            (directory / helper).unlink()

    def test_build_publication_validates_staged_content_mode_and_type(self):
        self.build()
        first, second = self.repo / "AGENTS-LINUX.md", self.repo / "AGENTS-MAC.md"
        originals = {path: path.read_bytes() for path in self.repo.glob("AGENTS-*.md")}
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n暂存提交校验测试。\n", encoding="utf-8")
        outside, held, marker = (self.root / name for name in ("stage-outside", "stage-held", "stage-marker"))
        outside.write_bytes(b"outside")
        directory = self.restricted_rename_path()
        for helper, executable in ((name, shutil.which(name)) for name in ("perl", "python3")):
            if not executable: continue
            (directory / helper).symlink_to(executable)
            for existing in (False, True):
                for mutation in ("content", "mode", "symlink"):
                    with self.subTest(helper=helper, existing=existing, mutation=mutation):
                        second.unlink(missing_ok=True)
                        if existing: second.write_bytes(originals[second]); second.chmod(0o644)
                        if mutation == "content": action = 'printf corrupt-stage > "$2"'
                        elif mutation == "mode": action = 'chmod 400 "$2"'
                        else: action = (f'{shlex.quote(shutil.which("mv"))} -f "$2" {shlex.quote(str(held))}; '
                                        f'ln -s {shlex.quote(str(outside))} "$2"')
                        self.fake_atomic_mv(before='case "$2" in */.AGENTS-MAC.*) ' + action + '; '
                                            f'printf "%s" "$2" > {shlex.quote(str(marker))} ;; esac\n')
                        self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                        output = self.build("linux", "mac", ok=False)
                        self.assertNotIn("已生成", output)
                        self.assertIn("发布失败", output)
                        self.assertIn("暂存", output)
                        self.assertEqual(first.read_bytes(), originals[first])
                        if existing: self.assertEqual(second.read_bytes(), originals[second])
                        else: self.assertFalse(second.exists())
                        self.assertEqual(outside.read_bytes(), b"outside")
                        altered = Path(marker.read_text(encoding="utf-8"))
                        self.assertEqual(list(self.repo.glob(".AGENTS-*")), [altered])
                        if mutation == "content": self.assertEqual(altered.read_bytes(), b"corrupt-stage")
                        elif mutation == "mode": self.assertEqual(stat.S_IMODE(altered.stat().st_mode), 0o400)
                        else: self.assertEqual(os.readlink(altered), str(outside))
                        altered.unlink(); held.unlink(missing_ok=True)
            (directory / helper).unlink()

    def test_uninstall_noop_rechecks_snapshot_state(self):
        self.codex.mkdir()
        expected = f"@{self.repo}/{self.default_profile}\n".encode("utf-8")
        awk = shlex.quote(shutil.which("awk"))
        self.target.write_bytes(b"keep\n")
        self.fake_tool("awk", f'{awk} "$@" || exit $?\n'
                       f'printf "%s\\n" {shlex.quote(expected.decode("utf-8").strip())} > {shlex.quote(str(self.target))}\n')
        output = self.deploy("--uninstall", ok=False)
        self.assertIn("并发修改", output)
        self.assertNotIn("未找到当前仓库的引入行", output)
        self.assertEqual(self.target.read_bytes(), expected)
        (self.root / "bin/awk").unlink()
        directory = self.restricted_rename_path()
        for helper, executable in ((name, shutil.which(name)) for name in ("perl", "python3")):
            if not executable: continue
            self.target.unlink(missing_ok=True)
            wrapper = self.root / "uninstall-missing-race.py"
            wrapper.write_text('import os, subprocess, sys\na=sys.argv[1:]\n'
                               'if len(a)>2 and a[2]=="snapshot":\n'
                               f'    result=subprocess.run([{executable!r}, *a], capture_output=True)\n'
                               f'    with open({str(self.target)!r}, "wb") as target: target.write({expected!r})\n'
                               '    sys.stdout.buffer.write(result.stdout);sys.stderr.buffer.write(result.stderr);sys.exit(result.returncode)\n'
                               f'os.execv({executable!r}, [{executable!r}, *a])\n', encoding="utf-8")
            self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
            self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
            output = self.deploy("--uninstall", ok=False)
            self.assertIn("并发修改", output)
            self.assertNotIn("无需卸载", output)
            self.assertEqual(self.target.read_bytes(), expected)
            (self.root / "bin" / helper).unlink()

    def test_build_restore_rejects_same_target_symlink_backup_replacement(self):
        self.build()
        first = self.repo / "AGENTS-LINUX.md"
        source = self.root / "original-link-source"
        source.write_bytes(first.read_bytes())
        held, marker = self.root / "held-original-link", self.root / "replaced-link-backup"
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n链接备份恢复归属测试。\n", encoding="utf-8")
        directory = self.restricted_rename_path()
        for helper, executable in ((name, shutil.which(name)) for name in ("perl", "python3")):
            if not executable: continue
            first.unlink(); first.symlink_to(source)
            held.unlink(missing_ok=True)
            self.fake_tool(helper, 'if [ "$3" = restore ]; then '
                           f'{shlex.quote(shutil.which("mv"))} -f "$7" {shlex.quote(str(held))}; '
                           f'ln -s {shlex.quote(str(source))} "$7"; printf "%s" "$7" > {shlex.quote(str(marker))}; fi\n'
                           f'exec {shlex.quote(executable)} "$@"\n')
            self.fake_atomic_mv(before='case "$2" in */.AGENTS-MAC.*) exit 9 ;; esac\n')
            self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
            output = self.build("linux", "mac", ok=False)
            replacement = Path(marker.read_text(encoding="utf-8"))
            self.assertIn("备份身份或内容已改变", output)
            self.assertIn("保留渲染暂存目录", output)
            self.assertFalse(first.is_symlink())
            self.assertIn("链接备份恢复归属测试。", first.read_text(encoding="utf-8"))
            self.assertEqual(os.readlink(replacement), os.readlink(held))
            self.assertNotEqual(replacement.lstat().st_ino, held.lstat().st_ino)
            self.assertNotIn("链接备份恢复归属测试。", source.read_text(encoding="utf-8"))
            self.assertFalse((self.repo / ".AGENTS-build.lock").exists())
            for path in self.repo.glob(".AGENTS-*"): path.unlink()
            for path in self.tmpdir.glob("agents-build.*"): shutil.rmtree(path)
            (self.root / "bin" / helper).unlink()

    def test_default_tmpdir_is_private_and_clean(self):
        self.assertEqual(self.env["TMPDIR"], str(self.tmpdir))
        self.build()
        self.deploy("--no-git-pull", "--no-dev-link")
        self.assertEqual(list(self.tmpdir.iterdir()), [])

    def test_build_prepare_exclusive_collision_preserves_foreign_file(self):
        self.build()
        target = self.repo / "AGENTS-LINUX.md"
        original = target.read_bytes()
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n排他准备碰撞测试。\n", encoding="utf-8")
        collision = self.repo / ".AGENTS-LINUX.foreign"
        collision.write_bytes(b"foreign-owner-data")
        before = collision.stat()
        directory = self.restricted_rename_path()
        self.env["PREPARE_COLLISION"] = str(collision)
        for helper, executable in ((name, shutil.which(name)) for name in ("perl", "python3")):
            if not executable: continue
            needle = ('$path = $prefix . "." . $$ . "." . int(rand(1000000000));' if helper == "perl" else
                      'path = prefix + "." + str(os.getpid()) + "." + secrets.token_hex(8)')
            replacement = '$path = $ENV{PREPARE_COLLISION};' if helper == "perl" else 'path = os.environ["PREPARE_COLLISION"]'
            wrapper = self.root / "prepare-collision.py"
            wrapper.write_text('import os,sys\na=sys.argv[1:]\n'
                               f'if len(a)>2 and a[2]=="prepare": a[1]=a[1].replace({needle!r},{replacement!r},1)\n'
                               f'os.execv({executable!r},[{executable!r},*a])\n', encoding="utf-8")
            self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
            self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
            output = self.build("linux", ok=False)
            self.assertNotIn("已生成", output)
            self.assertEqual(collision.read_bytes(), b"foreign-owner-data")
            self.assertEqual(collision.stat().st_ino, before.st_ino)
            self.assertEqual(target.read_bytes(), original)
            self.assertEqual(list(self.repo.glob(".AGENTS-*")), [collision])
            (self.root / "bin" / helper).unlink()

    def test_build_symlink_backup_validates_before_adopting_owner(self):
        self.build()
        target, source, held, outside = (self.repo / "AGENTS-LINUX.md", self.root / "source", self.root / "held-link", self.root / "outside")
        source.write_bytes(target.read_bytes()); outside.write_bytes(b"outside")
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n链接备份采纳前校验。\n", encoding="utf-8")
        directory = self.restricted_rename_path()
        self.env.update(ADOPT_HELD=str(held), ADOPT_OUTSIDE=str(outside))
        for helper, executable in ((name, shutil.which(name)) for name in ("perl", "python3")):
            if not executable: continue
            for kind in ("file", "symlink"):
                with self.subTest(helper=helper, kind=kind):
                    target.unlink(); target.symlink_to(source)
                    if helper == "perl":
                        needle = '                @created = Time::HiRes::lstat($src);'
                        change = ('open(my $foreign, ">", $src) or die $!; print {$foreign} "foreign-data"; close($foreign);' if kind == "file" else
                                  'symlink($ENV{ADOPT_OUTSIDE},$src) or die $!;')
                        replacement = 'rename($src,$ENV{ADOPT_HELD}) or die $!; ' + change + '\n' + needle
                    else:
                        needle = '                    created = os.lstat(src)'
                        change = ('                    with open(src,"wb") as foreign: foreign.write(b"foreign-data")\n' if kind == "file" else
                                  '                    os.symlink(os.environ["ADOPT_OUTSIDE"],src)\n')
                        replacement = '                    os.rename(src,os.environ["ADOPT_HELD"])\n' + change + needle
                    wrapper = self.root / "adopt-link.py"
                    wrapper.write_text('import os,sys\na=sys.argv[1:]\n'
                                       f'if len(a)>2 and a[2]=="backup": a[1]=a[1].replace({needle!r},{replacement!r},1)\n'
                                       f'os.execv({executable!r},[{executable!r},*a])\n', encoding="utf-8")
                    self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    output = self.build("linux", ok=False)
                    self.assertIn("创建后已换主", output)
                    self.assertEqual(os.readlink(target), str(source))
                    remaining = list(self.repo.glob(".AGENTS-backup.*"))
                    self.assertEqual(len(remaining), 1)
                    if kind == "file": self.assertEqual(remaining[0].read_bytes(), b"foreign-data")
                    else: self.assertEqual(os.readlink(remaining[0]), str(outside))
                    self.assertEqual(outside.read_bytes(), b"outside")
                    remaining[0].unlink(); held.unlink()
            (self.root / "bin" / helper).unlink()

    def test_post_link_source_replacement_is_not_unlinked(self):
        self.build()
        originals = {p: p.read_bytes() for p in self.repo.glob("AGENTS-*.md")}
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n链接发布后源归属测试。\n", encoding="utf-8")
        directory = self.restricted_rename_path()
        outside, held, marker = (self.root / name for name in ("post-link-outside", "post-link-held", "post-link-marker"))
        outside.write_bytes(b"outside")
        self.env.update(POST_LINK_HELD=str(held), POST_LINK_OUTSIDE=str(outside), POST_LINK_MARKER=str(marker))
        for helper, executable in ((name, shutil.which(name)) for name in ("perl", "python3")):
            if not executable: continue
            for script in ("build", "agents", "env"):
                for kind in ("file", "symlink"):
                    with self.subTest(helper=helper, script=script, kind=kind):
                        codex = self.root / f"post-link-{helper}-{script}-{kind}"
                        codex.mkdir()
                        destination = self.repo / "AGENTS-MAC.md" if script == "build" else codex / ("AGENTS.md" if script == "agents" else "agent-env.sh")
                        if script == "build": destination.unlink(missing_ok=True)
                        self.env["POST_LINK_TARGET"] = str(destination)
                        if helper == "perl":
                            needle = '      my @linked_source = Time::HiRes::lstat($stage);'
                            change = ('open(my $f, ">", $stage) or die $!; print {$f} "foreign-data"; close($f);' if kind == "file" else
                                      'symlink($ENV{POST_LINK_OUTSIDE},$stage) or die $!;')
                            replacement = ('if ($output eq $ENV{POST_LINK_TARGET}) { rename($stage,$ENV{POST_LINK_HELD}) or die $!; ' + change +
                                           'open(my $m, ">",$ENV{POST_LINK_MARKER}) or die $!; print {$m} $stage; close($m); }\n' + needle)
                        else:
                            needle = '        try: linked_source = os.lstat(stage)'
                            change = ('            with open(stage,"wb") as foreign: foreign.write(b"foreign-data")\n' if kind == "file" else
                                      '            os.symlink(os.environ["POST_LINK_OUTSIDE"],stage)\n')
                            replacement = ('        if output == os.environ["POST_LINK_TARGET"]:\n'
                                           '            os.rename(stage,os.environ["POST_LINK_HELD"])\n' + change +
                                           '            with open(os.environ["POST_LINK_MARKER"],"w",encoding="utf-8") as marker: marker.write(stage)\n' + needle)
                        wrapper = self.root / "post-link-wrapper.py"
                        wrapper.write_text('import os,sys\na=sys.argv[1:]\n'
                                           f'if len(a)>1: a[1]=a[1].replace({needle!r},{replacement!r},1)\n'
                                           f'os.execv({executable!r},[{executable!r},*a])\n', encoding="utf-8")
                        self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                        self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                        if script == "build":
                            output = self.build("linux", "mac", ok=False)
                            self.assertFalse(destination.exists())
                            self.assertEqual((self.repo / "AGENTS-LINUX.md").read_bytes(), originals[self.repo / "AGENTS-LINUX.md"])
                        else:
                            args = ["--no-git-pull", "--no-dev-link", "--codex-home", str(codex)]
                            if script == "agents": args.append("--no-env-file")
                            output = self.deploy(*args, ok=False)
                            self.assertTrue(destination.is_file())
                        self.assertIn("暂存名字在链接发布后已换主", output)
                        foreign = Path(marker.read_text(encoding="utf-8"))
                        if kind == "file": self.assertEqual(foreign.read_bytes(), b"foreign-data")
                        else: self.assertEqual(os.readlink(foreign), str(outside))
                        self.assertEqual(outside.read_bytes(), b"outside")
                        foreign.unlink(); held.unlink()
            (self.root / "bin" / helper).unlink()

    def test_deploy_private_preparation_does_not_follow_replaced_names(self):
        directory = self.restricted_rename_path()
        outside, held, marker = (self.root / name for name in ("prepare-outside", "prepare-held", "prepare-marker"))
        outside.write_bytes(b"outside-data"); outside.chmod(0o600)
        os.utime(outside, ns=(1000000000,1000000000))
        outside_time = outside.stat().st_mtime_ns
        self.env.update(PRIVATE_OUTSIDE=str(outside), PRIVATE_HELD=str(held), PRIVATE_MARKER=str(marker))
        for helper, executable in ((name, shutil.which(name)) for name in ("perl", "python3")):
            if not executable: continue
            for phase in ("snapshot", "preview", "agents", "env"):
                for kind in ("file", "symlink"):
                    with self.subTest(helper=helper, phase=phase, kind=kind):
                        codex = self.root / f"private-{helper}-{phase}-{kind}"
                        codex.mkdir()
                        suffix = {"snapshot":"agents-snapshot","preview":"agents-preview","agents":".AGENTS.md","env":".agent-env.sh"}[phase]
                        if helper == "perl":
                            needle = '$created_owner = owner(Time::HiRes::stat($out)); $allocated = 1; last;'
                            change = ('open(my $f, ">",$candidate) or die $!; print {$f} "foreign-data"; close($f);' if kind == "file" else
                                      'symlink($ENV{PRIVATE_OUTSIDE},$candidate) or die $!;')
                            replacement = ('$created_owner = owner(Time::HiRes::stat($out)); rename($candidate,$ENV{PRIVATE_HELD}) or die $!; ' + change +
                                           'open(my $m, ">",$ENV{PRIVATE_MARKER}) or die $!; print {$m} $candidate; close($m); $allocated = 1; last;')
                        else:
                            needle = '            created_owner = owner(os.fstat(out.fileno())); break'
                            change = ('            with open(candidate,"wb") as foreign: foreign.write(b"foreign-data")\n' if kind == "file" else
                                      '            os.symlink(os.environ["PRIVATE_OUTSIDE"],candidate)\n')
                            replacement = ('            created_owner = owner(os.fstat(out.fileno()))\n'
                                           '            os.rename(candidate,os.environ["PRIVATE_HELD"])\n' + change +
                                           '            with open(os.environ["PRIVATE_MARKER"],"w",encoding="utf-8") as marker: marker.write(candidate)\n            break')
                        wrapper = self.root / "private-prepare.py"
                        predicate = f'(a[2]=="snapshot" and a[4].endswith({suffix!r}))' if phase == "snapshot" else f'(a[2]=="prepare" and a[3].endswith({suffix!r}))'
                        wrapper.write_text('import os,sys\na=sys.argv[1:]\n'
                                           f'if len(a)>4 and {predicate}: a[1]=a[1].replace({needle!r},{replacement!r},1)\n'
                                           f'os.execv({executable!r},[{executable!r},*a])\n', encoding="utf-8")
                        self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                        self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                        args = ["--no-git-pull","--no-dev-link","--codex-home",str(codex)]
                        if phase != "env": args.append("--no-env-file")
                        self.deploy(*args, ok=False)
                        self.assertFalse((codex / "AGENTS.md").exists())
                        self.assertEqual(outside.read_bytes(), b"outside-data")
                        self.assertEqual(stat.S_IMODE(outside.stat().st_mode), 0o600)
                        self.assertEqual(outside.stat().st_mtime_ns, outside_time)
                        foreign = Path(marker.read_text(encoding="utf-8"))
                        if kind == "file": self.assertEqual(foreign.read_bytes(), b"foreign-data")
                        else: self.assertEqual(os.readlink(foreign), str(outside))
                        foreign.unlink(); held.unlink()
            (self.root / "bin" / helper).unlink()

    def test_deploy_backup_cleanup_preserves_replaced_object(self):
        directory = self.restricted_rename_path()
        held, marker = self.root / "backup-held", self.root / "backup-marker"
        for helper, executable in ((name, shutil.which(name)) for name in ("perl","python3")):
            if not executable: continue
            for kind in ("file","symlink"):
                codex = self.root / f"backup-clean-{helper}-{kind}"
                codex.mkdir(); target = codex / "AGENTS.md"
                target.symlink_to(self.repo / self.default_profile)
                wrapper = self.root / "backup-clean-wrapper.py"
                wrapper.write_text('import os,sys\nfrom pathlib import Path\na=sys.argv[1:]\n'
                                   f'if len(a)>3 and a[2]=="commit" and a[3]=={str(target)!r}:\n'
                                   f'    backup=next(Path({str(codex)!r}).glob("AGENTS.md.bak-*"))\n'
                                   f'    os.rename(backup,{str(held)!r})\n'
                                   + ('    backup.write_bytes(b"foreign-backup")\n' if kind == "file" else
                                      f'    backup.symlink_to({str(self.repo / self.default_profile)!r})\n') +
                                   f'    Path({str(marker)!r}).write_text(str(backup),encoding="utf-8")\n    sys.exit(9)\n'
                                   f'os.execv({executable!r},[{executable!r},*a])\n', encoding="utf-8")
                self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                output = self.deploy("--no-git-pull","--no-dev-link","--no-env-file","--codex-home",str(codex),ok=False)
                self.assertIn("未删除", output)
                foreign = Path(marker.read_text(encoding="utf-8"))
                if kind == "file": self.assertEqual(foreign.read_bytes(), b"foreign-backup")
                else: self.assertEqual(os.readlink(foreign), str(self.repo / self.default_profile))
                self.assertTrue(target.is_symlink())
                foreign.unlink(); held.unlink()
            (self.root / "bin" / helper).unlink()

    def test_gnu_repeated_link_target_hex_is_not_folded(self):
        mv = shutil.which("gmv") or shutil.which("mv")
        if b"-T" not in subprocess.run([mv,"--help"],capture_output=True).stdout: self.skipTest("无 GNU mv -T")
        directory = self.restricted_rename_path()
        (directory / "mv").write_text('#!/bin/sh\nif [ "$1" = --help ]; then printf "%s\\n" -T; exit 0; fi\n'+f'exec {shlex.quote(mv)} "$@"\n',encoding="utf-8")
        name = "a" * 64 + ".md"
        (self.repo / name).write_bytes(b"# old repeated link\n")
        target = self.repo / "AGENTS.md"; target.symlink_to(name)
        self.env["PATH"] = str(directory)
        self.deploy("--no-git-pull","--no-dev-link","--no-env-file","--codex-home",str(self.repo))
        backups = list(self.repo.glob("AGENTS.md.bak-*"))
        self.assertEqual(len(backups),1)
        self.assertEqual(os.readlink(backups[0]),name)
        self.assertFalse(target.is_symlink())

    def test_deploy_commit_rejects_replaced_private_stage(self):
        helpers = [(name, shutil.which(name)) for name in ("perl", "python3")] + [("gnu", None)]
        directory = self.restricted_rename_path()
        mv = shutil.which("gmv") or shutil.which("mv")
        (directory / "mv").write_text('#!/bin/sh\nif [ "$1" = --help ]; then printf "%s\\n" -T; exit 0; fi\n' + f'exec {shlex.quote(mv)} "$@"\n', encoding="utf-8")
        outside, held, marker = (self.root / name for name in ("commit-stage-outside", "commit-stage-held", "commit-stage-marker"))
        outside.write_bytes(b"untouched outside")
        original_script = (self.repo / "deploy-agents.sh").read_text(encoding="utf-8")
        for helper, executable in helpers:
            if helper != "gnu" and not executable: continue
            for phase in ("agents", "env"):
                for kind in ("file", "symlink"):
                    with self.subTest(helper=helper, phase=phase, kind=kind):
                        script = self.repo / "deploy-agents.sh"
                        script.write_text(original_script, encoding="utf-8")
                        codex = self.root / f"commit-stage-{helper}-{phase}-{kind}"
                        codex.mkdir()
                        target = codex / ("AGENTS.md" if phase == "agents" else "agent-env.sh")
                        target.write_bytes(b"keep original bytes\n"); target.chmod(0o600)
                        if helper == "gnu":
                            needle = '  stage_current="$(fallback_target_state "$3")" || return 1'
                            change = f'{shlex.quote(mv)} -f -- "$3" {shlex.quote(str(held))} || return 1\n'
                            change += ('  printf %s foreign-stage > "$3"\n' if kind == "file" else
                                       f'  ln -sT -- {shlex.quote(str(outside))} "$3" || return 1\n')
                            change += f'  printf %s "$3" > {shlex.quote(str(marker))}\n'
                            script.write_text(original_script.replace(needle, '  ' + change + needle, 1), encoding="utf-8")
                        else:
                            wrapper = self.root / "private-commit.py"
                            wrapper.write_text('import os,sys\nfrom pathlib import Path\na=sys.argv[1:]\n'
                                               f'if len(a)>4 and a[2]=="commit" and a[3]=={str(target)!r}:\n'
                                               f'    os.rename(a[4], {str(held)!r})\n'
                                               + ('    Path(a[4]).write_bytes(b"foreign-stage")\n' if kind == "file" else
                                                  f'    os.symlink({str(outside)!r}, a[4])\n') +
                                               f'    Path({str(marker)!r}).write_text(a[4],encoding="utf-8")\n'
                                               f'os.execv({executable!r},[{executable!r},*a])\n', encoding="utf-8")
                            self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                        self.env["PATH"] = ((str(self.root / "bin") + ":") if helper != "gnu" else "") + str(directory)
                        args = ["--no-git-pull", "--no-dev-link", "--codex-home", str(codex)]
                        if phase == "agents": args.append("--no-env-file")
                        output = self.deploy(*args, ok=False)
                        self.assertNotIn("已更新：", output)
                        self.assertNotIn("已写入环境变量文件", output)
                        self.assertIn("未删除", output)
                        self.assertEqual(target.read_bytes(), b"keep original bytes\n")
                        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
                        foreign = Path(marker.read_text(encoding="utf-8"))
                        if kind == "file": self.assertEqual(foreign.read_bytes(), b"foreign-stage")
                        else: self.assertEqual(os.readlink(foreign), str(outside))
                        self.assertEqual(outside.read_bytes(), b"untouched outside")
                        foreign.unlink(); held.unlink()
            if helper != "gnu": (self.root / "bin" / helper).unlink()

    def test_deploy_verified_preview_and_snapshot_cleanup_preserves_foreign_names(self):
        directory = self.restricted_rename_path()
        outside, held, marker = (self.root / name for name in ("verified-outside", "verified-held", "verified-marker"))
        outside.write_bytes(b"external file")
        for helper, executable in ((name, shutil.which(name)) for name in ("perl", "python3")):
            if not executable: continue
            for phase in ("snapshot", "preview"):
                for kind in ("file", "symlink"):
                    with self.subTest(helper=helper, phase=phase, kind=kind):
                        codex = self.root / f"verified-{helper}-{phase}-{kind}"
                        codex.mkdir(); target = codex / "AGENTS.md"
                        target.write_bytes(b"keep configuration\n")
                        if helper == "perl":
                            needle = '          print "$candidate\\n$proof\\n$created_owner";'
                            change = ('open(my $f, ">", $candidate) or die $!; print {$f} "foreign-private"; close($f); ' if kind == "file" else
                                      f'symlink({self.perl_path(outside)},$candidate) or die $!; ')
                            replacement = (f'rename($candidate,{self.perl_path(held)}) or die $!; ' + change +
                                           f'open(my $m, ">",{self.perl_path(marker)}) or die $!; print {{$m}} $candidate; close($m);\n' + needle)
                        else:
                            needle = '        sys.stdout.write(candidate + "\\n" + proof + "\\n" + created_owner)'
                            change = ('        with open(candidate,"wb") as f: f.write(b"foreign-private")\n' if kind == "file" else
                                      f'        os.symlink({str(outside)!r},candidate)\n')
                            replacement = (f'        os.rename(candidate,{str(held)!r})\n' + change +
                                           f'        with open({str(marker)!r},"w",encoding="utf-8") as f: f.write(candidate)\n' + needle)
                        predicate = 'a[2]=="snapshot"' if phase == "snapshot" else 'a[2]=="prepare" and a[3].endswith("agents-preview")'
                        wrapper = self.root / "verified-private.py"
                        wrapper.write_text('import os,sys\na=sys.argv[1:]\n'
                                           f'if len(a)>4 and {predicate}:\n'
                                           f'    if {needle!r} not in a[1]: raise RuntimeError("缺少已验证私有对象事件点")\n'
                                           f'    a[1]=a[1].replace({needle!r},{replacement!r},1)\n'
                                           f'os.execv({executable!r},[{executable!r},*a])\n', encoding="utf-8")
                        self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                        self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                        output = self.deploy("--no-git-pull", "--no-dev-link", "--no-env-file", "--codex-home", str(codex), ok=False)
                        self.assertIn("未删除", output)
                        self.assertEqual(target.read_bytes(), b"keep configuration\n")
                        foreign = Path(marker.read_text(encoding="utf-8"))
                        if kind == "file": self.assertEqual(foreign.read_bytes(), b"foreign-private")
                        else: self.assertEqual(os.readlink(foreign), str(outside))
                        self.assertEqual(outside.read_bytes(), b"external file")
                        foreign.unlink(); held.unlink()
            (self.root / "bin" / helper).unlink()

    def test_gnu_post_link_source_replacement_is_not_unlinked(self):
        mv = shutil.which("gmv") or shutil.which("mv")
        if b"-T" not in subprocess.run([mv,"--help"],capture_output=True).stdout: self.skipTest("无 GNU mv -T")
        ln = shutil.which("gln") or shutil.which("ln")
        directory = self.restricted_rename_path()
        (directory / "mv").write_text('#!/bin/sh\nif [ "$1" = --help ]; then printf "%s\\n" -T; exit 0; fi\n' + f'exec {shlex.quote(mv)} "$@"\n', encoding="utf-8")
        held, marker, outside = (self.root / name for name in ("gnu-link-held", "gnu-link-marker", "gnu-link-outside"))
        outside.write_bytes(b"outside")
        for phase in ("agents", "env"):
            for kind in ("file", "symlink"):
                with self.subTest(phase=phase, kind=kind):
                    codex = self.root / f"gnu-postlink-{phase}-{kind}"
                    codex.mkdir(); target = codex / ("AGENTS.md" if phase == "agents" else "agent-env.sh")
                    change = ('printf %s foreign-gnu > "$src"\n' if kind == "file" else
                              f'{shlex.quote(ln)} -sT -- {shlex.quote(str(outside))} "$src"\n')
                    (directory / "ln").unlink(missing_ok=True)
                    tool = directory / "ln"
                    tool.write_text('#!/bin/sh\n' + f'{shlex.quote(ln)} "$@" || exit $?\n'
                                    + f'if [ "$1" = -T ] && [ "$4" = {shlex.quote(str(target))} ]; then\n'
                                    + f'  src="$3"; {shlex.quote(mv)} -f -- "$src" {shlex.quote(str(held))}\n'
                                    + change + f'printf %s "$src" > {shlex.quote(str(marker))}\nfi\n', encoding="utf-8")
                    tool.chmod(0o755)
                    self.env["PATH"] = str(directory)
                    args = ["--no-git-pull", "--no-dev-link", "--codex-home", str(codex)]
                    if phase == "agents": args.append("--no-env-file")
                    output = self.deploy(*args, ok=False)
                    self.assertIn("暂存名字在链接发布后已换主", output)
                    foreign = Path(marker.read_text(encoding="utf-8"))
                    if kind == "file": self.assertEqual(foreign.read_bytes(), b"foreign-gnu")
                    else: self.assertEqual(os.readlink(foreign), str(outside))
                    self.assertEqual(target.stat().st_ino, held.stat().st_ino)
                    self.assertEqual(outside.read_bytes(), b"outside")
                    foreign.unlink(); held.unlink()

    def test_gnu_preparation_keeps_descriptor_metadata_and_foreign_names(self):
        mv = shutil.which("gmv") or shutil.which("mv")
        if b"-T" not in subprocess.run([mv, "--help"], capture_output=True).stdout:
            self.skipTest("无 GNU mv -T")
        directory = self.restricted_rename_path()
        (directory / "mv").write_text('#!/bin/sh\nif [ "$1" = --help ]; then printf "%s\\n" -T; exit 0; fi\n' + f'exec {shlex.quote(mv)} "$@"\n', encoding="utf-8")
        real_chmod, ln = (shutil.which(name) for name in ("chmod", "ln"))
        outside, held, marker = (self.root / name for name in ("gnu-private-outside", "gnu-private-held", "gnu-private-marker"))
        outside.write_bytes(b"outside protected"); outside.chmod(0o600)
        os.utime(outside, ns=(1000000000, 1000000000))
        for phase, prefix in (("snapshot", "agents-snapshot"), ("preview", "agents-preview"),
                              ("agents", ".AGENTS.md"), ("env", ".agent-env.sh")):
            for kind in ("file", "symlink"):
                with self.subTest(phase=phase, kind=kind):
                    codex = self.root / f"gnu-private-{phase}-{kind}"
                    codex.mkdir(); target = codex / "AGENTS.md"
                    target.write_bytes(b"keep config\n")
                    change = ('printf %s foreign-private > "$candidate"\n' if kind == "file" else
                              f'{shlex.quote(ln)} -s -- {shlex.quote(str(outside))} "$candidate"\n')
                    tool = directory / "chmod"
                    tool.unlink(missing_ok=True)
                    tool.write_text('#!/bin/sh\n'
                                    + 'if [ "$2" = /dev/fd/7 ]; then\n'
                                    + f'  for candidate in "$TMPDIR"/{prefix}.* {shlex.quote(str(codex))}/{prefix}.*; do\n'
                                    + '  [ "$candidate" -ef /dev/fd/7 ] || continue\n'
                                    + f'  case "$candidate" in */{prefix}.*)\n'
                                    + f'    {shlex.quote(mv)} -f -- "$candidate" {shlex.quote(str(held))} || exit $?\n'
                                    + change + f'    printf %s "$candidate" > {shlex.quote(str(marker))}\n'
                                    + '  ;; esac\n  done\nfi\n'
                                    + f'exec {shlex.quote(real_chmod)} "$@"\n', encoding="utf-8")
                    tool.chmod(0o755)
                    self.env["PATH"] = str(directory)
                    args = ["--no-git-pull", "--no-dev-link", "--codex-home", str(codex)]
                    if phase != "env": args.append("--no-env-file")
                    output = self.deploy(*args, ok=False)
                    self.assertIn("未删除", output)
                    self.assertEqual(target.read_bytes(), b"keep config\n")
                    foreign = Path(marker.read_text(encoding="utf-8"))
                    if kind == "file": self.assertEqual(foreign.read_bytes(), b"foreign-private")
                    else: self.assertEqual(os.readlink(foreign), str(outside))
                    self.assertEqual(outside.read_bytes(), b"outside protected")
                    self.assertEqual(stat.S_IMODE(outside.stat().st_mode), 0o600)
                    self.assertEqual(outside.stat().st_mtime_ns, 1000000000)
                    foreign.unlink(); held.unlink()

    def test_build_partial_link_signal_registers_publication_without_command_substitution(self):
        self.build()
        first, second = self.repo / "AGENTS-LINUX.md", self.repo / "AGENTS-MAC.md"
        original, original_second = first.read_bytes(), second.read_bytes()
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n链接发布信号登记测试。\n", encoding="utf-8")
        directory = self.restricted_rename_path()
        for helper, executable in ((name, shutil.which(name)) for name in ("perl", "python3")):
            if not executable: continue
            for group in (False, True):
                with self.subTest(helper=helper, group=group):
                    first.unlink()
                    if helper == "perl":
                        needle = '      my @linked_source = Time::HiRes::lstat($stage);'
                        kill = 'kill "TERM", -getpgrp();' if group else 'kill "TERM", $$;'
                        replacement = kill + "\n" + needle
                    else:
                        needle = '        try: linked_source = os.lstat(stage)'
                        kill = 'os.killpg(os.getpgrp(), signal.SIGTERM)' if group else 'os.kill(os.getpid(), signal.SIGTERM)'
                        replacement = '        import signal\n        ' + kill + "\n" + needle
                    wrapper = self.root / "partial-link-signal.py"
                    wrapper.write_text('import os,sys\na=sys.argv[1:]\n'
                                       f'if len(a)>1: a[1]=a[1].replace({needle!r},{replacement!r},1)\n'
                                       f'os.execv({executable!r},[{executable!r},*a])\n', encoding="utf-8")
                    self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    result = subprocess.run(["bash", str(self.repo / "build.sh"), "linux", "mac"],
                                            env=self.env, capture_output=True, timeout=15, start_new_session=True)
                    self.assertEqual(result.returncode, 143, result.stdout + result.stderr)
                    self.assertFalse(first.exists())
                    self.assertEqual(second.read_bytes(), original_second)
                    self.assertFalse(list(self.repo.glob(".AGENTS-*")))
                    self.assertFalse(list(self.tmpdir.iterdir()))
                    first.write_bytes(original)
            (self.root / "bin" / helper).unlink()
        script = (self.repo / "build.sh").read_text(encoding="utf-8")
        publication = script.split("PUBLISH_IN_PROGRESS=1", 1)[1]
        self.assertNotIn("$(file_identity", publication)
        self.assertNotIn("file_identity()", script)
        self.assertIn("owned_file matches", publication)

    def test_build_prepare_in_place_mutation_after_close_is_not_unlinked(self):
        self.build()
        target = self.repo / "AGENTS-LINUX.md"
        original = target.read_bytes()
        module = self.repo / "src/common/communication.md"
        module.write_text(module.read_text(encoding="utf-8") + "\n准备关闭后原地修改测试。\n", encoding="utf-8")
        marker = self.root / "prepare-inplace-marker"
        directory = self.restricted_rename_path()
        self.env["PREPARE_INPLACE_MARKER"] = str(marker)
        for helper, executable in ((name, shutil.which(name)) for name in ("perl", "python3")):
            if not executable: continue
            for mutation in ("content", "mode"):
                with self.subTest(helper=helper, mutation=mutation):
                    marker.unlink(missing_ok=True)
                    if helper == "perl":
                        needle = '          die "暂存文件已并发修改：$path\\n" unless state() eq $proof;'
                        change = ('open(my $f, ">", $path) or die $!; print {$f} "in-place-mutated"; close($f); '
                                  if mutation == "content" else 'chmod(0400, $path) or die $!; ')
                        replacement = ('my $ino = (lstat($path))[1]; ' + change +
                                       'open(my $m, ">", $ENV{PREPARE_INPLACE_MARKER}) or die $!; '
                                       'print {$m} "$path\\n$ino"; close($m);\n' + needle)
                    else:
                        needle = '        if state(path) != proof: raise RuntimeError(f"暂存文件已并发修改：{path}")'
                        change = ('        with open(path, "wb") as f: f.write(b"in-place-mutated")\n'
                                  if mutation == "content" else '        os.chmod(path, 0o400)\n')
                        replacement = ('        ino = os.lstat(path).st_ino\n' + change +
                                       '        with open(os.environ["PREPARE_INPLACE_MARKER"], "w", encoding="utf-8") as m: '
                                       'm.write(f"{path}\\n{ino}")\n' + needle)
                    wrapper = self.root / "prepare-inplace.py"
                    wrapper.write_text('import os, sys\na = sys.argv[1:]\n'
                                       f'if len(a) > 2 and a[2] == "prepare":\n'
                                       f'    if {needle!r} not in a[1]: raise RuntimeError("缺少 prepare 核验注入点")\n'
                                       f'    a[1] = a[1].replace({needle!r}, {replacement!r}, 1)\n'
                                       f'os.execv({executable!r}, [{executable!r}, *a])\n', encoding="utf-8")
                    self.fake_tool(helper, f'exec {shlex.quote(sys.executable)} {shlex.quote(str(wrapper))} "$@"\n')
                    self.env["PATH"] = str(self.root / "bin") + ":" + str(directory)
                    output = self.build("linux", ok=False)
                    self.assertIn("暂存文件已并发修改", output)
                    self.assertNotIn("已生成", output)
                    self.assertEqual(target.read_bytes(), original)
                    recorded_path, recorded_ino = marker.read_text(encoding="utf-8").splitlines()
                    mutated = Path(recorded_path)
                    self.assertTrue(mutated.is_file())
                    self.assertEqual(mutated.lstat().st_ino, int(recorded_ino))
                    self.assertEqual(list(self.repo.glob(".AGENTS-*")), [mutated])
                    if mutation == "content":
                        self.assertEqual(mutated.read_bytes(), b"in-place-mutated")
                    else:
                        self.assertEqual(stat.S_IMODE(mutated.stat().st_mode), 0o400)
                    mutated.unlink()
            (self.root / "bin" / helper).unlink()

    def test_windows_encoding_and_static_contracts(self):
        bat = (REPO / "deploy-agents.bat").read_bytes()
        self.assertNotIn(b"\n", bat.replace(b"\r\n", b""))
        self.assertTrue(bat.split(b"chcp 65001")[0].isascii())
        self.assertNotIn(b"setx ", bat)
        self.assertIn(b"%REPO_PATH%.", bat)
        self.assertIn(b"-Mode Validate", bat)
        bat_text = bat.decode("utf-8")
        self.assertLess(bat_text.index("-Mode Check"), bat_text.index('if "%RUN_GIT_PULL%"=="1" call :git_pull'))
        self.assertLess(bat_text.index("-Mode Validate"), bat_text.index('mkdir "%DEV_ROOT%"'))
        ps = (REPO / "deploy-agents.ps1").read_bytes()
        self.assertTrue(ps.startswith(b"\xef\xbb\xbf"))
        text = ps.decode("utf-8-sig")
        initial = text.split("$existing = [string[]]@()", 1)[1].split("if ($same) {", 1)[0]
        self.assertEqual(initial.count("[IO.File]::ReadAllBytes($target)"), 1)
        self.assertNotIn("[IO.File]::ReadAllLines", text)
        for term in ("SHA256]::Create()", "$sha.ComputeHash($Bytes)", "$Bytes.Length", "$Item.Target",
                     "$renderedKind", "$renderedFingerprint", "$reader.ReadLine()", "$currentKind -cne $renderedKind",
                     "$currentFingerprint -cne $renderedFingerprint", "[int]$Item.Attributes", "$Item.LastWriteTimeUtc.Ticks", "ReplaceFileW"):
            self.assertIn(term, text)
        commit_region = text.split("[IO.File]::WriteAllBytes($temp, $expected)", 1)[1]
        self.assertLess(commit_region.index("$currentKind -cne $renderedKind"), commit_region.index("[IO.File]::Move($target, $backup)"))
        same_branch = text.split("if ($same) {", 1)[1].split("$temp = Join-Path", 1)[0]
        self.assertLess(same_branch.index("Assert-TargetMetadata $item $target $repo $profileWritePath"),
                        same_branch.index('Write-Output "AGENTS.md 无需变更'))
        for term in ("Get-Item -LiteralPath $target", "Assert-AgentTargetSafety", "ReadAllBytes", "Get-TargetFingerprint", "$sameFingerprint -cne $renderedFingerprint"):
            self.assertIn(term, same_branch)
        for branch, fingerprint in ((same_branch, "$sameFingerprint = Get-TargetFingerprint"),
                                    (commit_region, "$currentFingerprint = Get-TargetFingerprint")):
            self.assertLess(branch.index(fingerprint), branch.index("Assert-TargetMetadata $item $target $repo $profileWritePath"))
        metadata = text.split("function Assert-TargetMetadata", 1)[1].split("\ntry {", 1)[0]
        for term in ("Get-Item -LiteralPath $Target -Force", "Assert-AgentTargetSafety", "Get-TargetMetadata $freshItem"):
            self.assertIn(term, metadata)
        for term in ("$Item.Length", "[int]$Item.Attributes", "$Item.LastWriteTimeUtc.Ticks", "ReparsePoint", "$Item.Target", "ToBase64String", "[char]0"):
            self.assertIn(term, text.split("function Get-TargetMetadata", 1)[1].split("function Assert-TargetMetadata", 1)[0])
        root_helper = text.split("function Remove-TrailingDirectorySeparator", 1)[1].split("function Test-PathCaseSensitive", 1)[0]
        self.assertIn("$Path.Length -gt $root.Length", root_helper)
        self.assertIn("[IO.Path]::GetPathRoot($Path)", root_helper)
        self.assertNotIn(".TrimEnd(", text)
        refreshed = text.split("[IO.File]::WriteAllBytes($temp, $expected)", 1)[1]
        self.assertLess(refreshed.index("Get-Item -LiteralPath $target -Force"), refreshed.index("[IO.File]::Move($target, $backup)"))
        self.assertLess(refreshed.index("Assert-AgentTargetSafety $item $target $repo $profileWritePath"), refreshed.index("[IO.File]::Replace"))
        self.assertIn("if ($item -and -not $isLink)", refreshed)
        self.assertIn("$item = $null", refreshed)
        agent_safety = text.split("function Assert-AgentTargetSafety", 1)[1].split("\ntry {", 1)[0]
        for term in ("ReparsePoint", "$item.PSIsContainer", "Resolve-PhysicalFile $target", "Test-RepoPath $resolved $repo"):
            self.assertIn(term, agent_safety)
        self.assertIn("Assert-ProfileAncestors $profileName $env:REPO_PATH $repo", text)
        bounded = text.split("function Resolve-RepoPathBounded", 1)[1].split("# 普通父目录", 1)[0]
        for term in ("[string]$AllowedRoot", "$pending.IndexOf", "$part -eq '..'", "$entry.Target",
                     "$jumps -gt 40", "Test-RepoPath $cursor $AllowedRoot $true",
                     "Test-RepoPath $next $AllowedRoot $true", "Get-RepoRelativePath $next $AllowedRoot"):
            self.assertIn(term, bounded)
        self.assertLess(bounded.index("Test-RepoPath $next $AllowedRoot $true"),
                        bounded.index("$next = Get-RepoRelativePath $next $AllowedRoot"))
        self.assertIn("[string]$AllowedRoot = ''", text)
        self.assertIn("return Resolve-RepoPathBounded $Path $AllowedRoot $AllowDirectory $Depth", text)
        self.assertIn("Resolve-PhysicalFile $cursor 0 $true $RepoPhysical", text)
        self.assertIn("$profilePhysical = Resolve-PhysicalFile $profilePath 0 $false $repo", text)
        self.assertIn("$profileParent = Resolve-PhysicalFile ([IO.Path]::GetDirectoryName($profilePath)) 0 $true $repo", text)
        ancestors = text.split("function Assert-ProfileAncestors", 1)[1].split("function Assert-DeploymentPathSafety", 1)[0]
        for term in ("for ($i = 0; $i -lt $parts.Count", "Resolve-PhysicalFile $cursor 0 $true",
                     "Test-RepoPath $cursor $RepoPhysical $true", "$entry.PSIsContainer", "$parts.Count - 1"):
            self.assertIn(term, ancestors)
        self.assertLess(text.index("Assert-ProfileAncestors $profileName $env:REPO_PATH $repo"), text.index("$profileItem ="))
        self.assertIn("$profilePhysical = Resolve-PhysicalFile $profilePath", text)
        self.assertIn("$profileParent = Resolve-PhysicalFile ([IO.Path]::GetDirectoryName($profilePath))", text)
        self.assertIn("Test-RepoPath $profileParent $repo $true", text)
        self.assertIn("$profileWritePath = [IO.Path]::Combine($profileParent, [IO.Path]::GetFileName($profilePath))", text)
        self.assertIn("@('@' + $profileWritePath)", text)
        self.assertIn("已引入配置：@$profileWritePath", text)
        self.assertIn("Join-Path $physicalParent $next", text)
        self.assertIn("Join-Path ([IO.Path]::GetPathRoot($physicalParent))", text)
        safety = text.split("function Assert-DeploymentPathSafety", 1)[1].split("\ntry {", 1)[0]
        planned = text.split("function Resolve-PlannedPath", 1)[1].split("function Assert-DeploymentPathSafety", 1)[0]
        self.assertIn("-not $entry.PSIsContainer", planned)
        self.assertIn("-not $physicalEntry.PSIsContainer", planned)
        self.assertIn("Resolve-PlannedPath $env:CODEX_HOME", safety)
        for term in ("Resolve-PlannedPath $DevRoot", "$logicalReserved", "$physicalReserved",
                     "Test-RepoPath $pair.Directory $pair.Reserved $true"):
            self.assertIn(term, safety)
        self.assertNotIn("OrdinalIgnoreCase", safety)
        self.assertIn("$plannedProfile = Resolve-PlannedPath $profilePath", text)
        self.assertIn("Test-RepoPath $plannedProfile $repo", text)
        self.assertLess(text.index("Assert-DeploymentPathSafety $env:DEV_ROOT $target"),
                        text.index("if ($Mode -eq 'Check' -or $Mode -eq 'Validate')"))
        for term in ("function Test-PathCaseSensitive", "NtQueryInformationFile", "out flags, 4, 71",
                     "flags & 0x1", "if (result != 0) return -1", "if ($flags -lt 0)", "$RequireKnownCase", "SafeFileHandle", "using (SafeFileHandle", "Test-PathCaseSensitive $parent",
                     "[StringComparison]::Ordinal", "[StringComparison]::OrdinalIgnoreCase",
                     "Test-RepoPath $profilePhysical $repo", "Test-RepoPath $resolved $repo",
                     "Test-RepoImport $_ $env:REPO_PATH", "Test-RepoImport $_ $repo"):
            self.assertIn(term, text)
        repo_test = text.split("function Test-RepoPath", 1)[1].split("function Test-RepoImport", 1)[0]
        self.assertIn("for ($i = 0; $i -lt $rootParts.Count", repo_test)
        self.assertIn("$parts[$i].Equals($rootParts[$i], $comparison)", repo_test)
        self.assertNotIn("$_.StartsWith($repoPrefix", text)
        self.assertNotIn("$_.StartsWith($physicalPrefix", text)
        for term in ("NullString]::Value", "$backupMoved", "WriteAllBytes", "ReadAllBytes", "SetEnvironmentVariable",
                     "$previous", "Exists = $exists", "DeleteValue", "DoNotExpandEnvironmentNames"):
            self.assertIn(term, text)
        for term in ("GEMINI_CONFIG_DIR", "GEMINI_TARGET", "--gemini-config-dir", "--no-codex", "--no-gemini",
                     "--only-codex", "--only-gemini", "DEPLOY_CODEX", "DEPLOY_GEMINI"):
            self.assertIn(term, bat_text)
        self.assertLess(bat_text.index("goto no_targets"), bat_text.index("-Mode Check"))
        for term in ("Resolve-PlannedPath $env:GEMINI_CONFIG_DIR", "$env:GEMINI_TARGET",
                     "$deployCodex", "$deployGemini", "'GEMINI_CONFIG_DIR'", "foreach ($target in $targets)"):
            self.assertIn(term, text)

    def test_gemini_dual_deploy_only_skip_uninstall_and_env(self):
        gemini_dir = self.home / ".gemini" / "config"
        gemini_target = gemini_dir / "AGENTS.md"
        gemini_dir.mkdir(parents=True)
        gemini_target.write_text("# Gemini 既有规则\n保留该行\n", encoding="utf-8")
        gemini_target.chmod(0o600)
        profile = self.repo / self.default_profile

        output = self.deploy("--no-git-pull", "--no-dev-link")
        self.assertIn(f"已更新：{self.target}", output)
        self.assertIn(f"已更新：{gemini_target}", output)
        self.assertIn(f"GEMINI_CONFIG_DIR={gemini_dir}", output)
        self.assertEqual(self.target.read_text(encoding="utf-8"), f"@{profile}\n")
        self.assertEqual(gemini_target.read_text(encoding="utf-8"), f"@{profile}\n# Gemini 既有规则\n保留该行\n")
        self.assertEqual(stat.S_IMODE(gemini_target.stat().st_mode), 0o600)
        env_text = (self.codex / "agent-env.sh").read_text(encoding="utf-8")
        self.assertIn(f"export GEMINI_CONFIG_DIR='{gemini_dir}'", env_text)

        preview = self.deploy("--no-git-pull", "--no-dev-link", "--profile", "AGENTS-MAC.md", "--dry-run")
        self.assertIn("[dry-run] AGENTS.md 将变更为", preview)
        self.assertEqual(self.target.read_text(encoding="utf-8"), f"@{profile}\n")
        self.assertEqual(gemini_target.read_text(encoding="utf-8"), f"@{profile}\n# Gemini 既有规则\n保留该行\n")

        self.deploy("--uninstall", "--only-gemini")
        self.assertEqual(self.target.read_text(encoding="utf-8"), f"@{profile}\n")
        self.assertEqual(gemini_target.read_text(encoding="utf-8"), "# Gemini 既有规则\n保留该行\n")

        custom_gemini = self.root / "custom-gemini"
        custom_target = custom_gemini / "AGENTS.md"
        shutil.rmtree(self.codex)
        output = self.deploy("--no-git-pull", "--no-dev-link", "--only-gemini", "--gemini-config-dir", str(custom_gemini))
        self.assertFalse(self.codex.exists())
        self.assertIn(f"已更新：{custom_target}", output)
        self.assertEqual(custom_target.read_text(encoding="utf-8"), f"@{profile}\n")

        shutil.rmtree(gemini_dir.parent)
        self.deploy("--no-git-pull", "--no-dev-link", "--only-codex")
        self.assertTrue(self.target.exists())
        self.assertFalse(gemini_dir.parent.exists())

        (self.repo / ".git").mkdir(exist_ok=True)
        self.fake_tool("git", 'touch "$HOME/git-called"\n')
        bad = self.deploy("--no-codex", "--no-gemini", ok=False)
        self.assertIn("不能同时跳过", bad)
        self.assertFalse((self.home / "git-called").exists())

        self.deploy("--no-git-pull", "--no-dev-link", "--gemini-config-dir", str(custom_gemini))
        self.deploy("--uninstall", "--gemini-config-dir", str(custom_gemini))
        self.assertEqual(self.target.read_text(encoding="utf-8"), "")
        self.assertEqual(custom_target.read_text(encoding="utf-8"), "")

    def test_gemini_safety_symlink_conflict_and_cr_lf(self):
        (self.repo / ".git").mkdir(exist_ok=True)
        self.fake_tool("git", 'touch "$HOME/git-called"\n')
        for char in ("\n", "\r"):
            bad_env = dict(self.env, GEMINI_CONFIG_DIR=str(self.root / "bad-gemini") + char + "x")
            self.assertIn("不允许包含", self.deploy(env=bad_env, ok=False))
            self.assertFalse(self.codex.exists())
            self.assertFalse((self.home / "git-called").exists())
            self.deploy("--gemini-config-dir", str(self.root / "bad-gemini") + char + "x", ok=False)
            self.assertFalse(self.codex.exists())

        outside = self.root / "outside-gemini.md"
        outside.write_text("keep outside\n", encoding="utf-8")
        gemini_dir = self.home / ".gemini" / "config"
        gemini_dir.mkdir(parents=True)
        gemini_target = gemini_dir / "AGENTS.md"
        gemini_target.symlink_to(outside)
        output = self.deploy("--no-dev-link", ok=False)
        self.assertIn("外部或失效软链接", output)
        self.assertFalse(self.codex.exists())
        self.assertFalse((self.home / "git-called").exists())
        self.assertEqual(outside.read_text(encoding="utf-8"), "keep outside\n")

        gemini_target.unlink()
        profile = self.repo / self.default_profile
        gemini_target.symlink_to(profile)
        conflict = self.deploy("--no-git-pull", "--no-dev-link", "--gemini-config-dir", str(self.target), ok=False)
        self.assertIn("路径冲突", conflict)
        self.assertFalse(self.codex.exists())

        self.deploy("--no-git-pull", "--no-dev-link")
        self.assertFalse(gemini_target.is_symlink())
        self.assertEqual(len(list(gemini_dir.glob("AGENTS.md.bak-*"))), 1)
        self.assertEqual(gemini_target.read_text(encoding="utf-8"), f"@{profile}\n")

        same_dir = self.root / "same-target-dir"
        same_out = self.deploy("--no-git-pull", "--no-dev-link", "--codex-home", str(same_dir), "--gemini-config-dir", str(same_dir))
        self.assertEqual(same_out.count(f"已更新：{same_dir / 'AGENTS.md'}"), 1)
        self.assertEqual((same_dir / "AGENTS.md").read_text(encoding="utf-8"), f"@{profile}\n")


if __name__ == "__main__":
    unittest.main(verbosity=2)
