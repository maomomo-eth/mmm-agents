#!/usr/bin/env bash
# 根据 src/platform/<平台>/manifest.txt 拼接 src/ 下的模块，生成仓库根目录的 AGENTS-<平台>.md。
set -euo pipefail

ORIG_ARGS=(${1+"$@"})
LOCK_TOKEN="${_AGENTS_BUILD_LOCK_VERIFIED:-}"
unset _AGENTS_BUILD_LOCK_VERIFIED
early_signal=""
if [ "$LOCK_TOKEN" = "$$" ]; then
  trap 'early_signal=130' INT
  trap 'early_signal=143' TERM
else
  trap 'exit 130' INT
  trap 'exit 143' TERM
fi

# 按字节处理文本，UTF-8 内容原样透传，避免依赖各系统是否提供 C.UTF-8。
export LC_ALL=C

die() { printf '错误：%s\n' "$*" >&2; exit 1; }
reject_newlines() {
  case "$2" in *$'\n'*|*$'\r'*) die "$1 不允许包含 CR 或 LF 换行符" ;; esac
}
# 哨兵保留路径自身的尾部 LF，解析成功后再明确拒绝 CR/LF。
capture_path() {
  local output_name="$1" captured_path
  shift
  captured_path="$(${1+"$@"} && printf x)" || return
  captured_path="${captured_path%x}"
  reject_newlines "$output_name（解析后）" "$captured_path"
  printf -v "$output_name" '%s' "$captured_path"
}
physical_dir() { (CDPATH='' cd -P -- "$1" && printf '%s' "$PWD"); }

# 持锁助手监督 Bash 子进程；子进程完成清理或在启动窗口死亡后，父进程再补清理锁。
build_lock() {
  local lock_runner="command"
  if [ "$1" = acquire ]; then lock_runner="exec"; fi
  if command -v perl >/dev/null 2>&1; then
    # shellcheck disable=SC2016 # 此处为 Perl 源码，美元符号必须原样传入解释器。
    "$lock_runner" perl -e '
      use Fcntl qw(:flock S_ISREG O_RDONLY O_RDWR O_CREAT O_NOFOLLOW O_NONBLOCK F_SETFD);
      use Errno qw(ENOENT ELOOP EISDIR EINTR EACCES ESRCH);
      use POSIX qw(SIGINT SIGTERM SIG_BLOCK SIG_UNBLOCK WIFSIGNALED WTERMSIG WEXITSTATUS);
      my ($op, $path, $bash, $script, @args) = @ARGV;
      my $file;
      my $child_pid;
      my $supervising = 0;
      sub state {
        my @name = lstat($path);
        if (!@name) { return 10 if $! == ENOENT; die "无法读取构建锁：$!\n"; }
        return 20 unless S_ISREG($name[2]);
        my @fd = stat($file);
        die "无法读取构建锁 FD：$!\n" unless @fd;
        return 20 unless S_ISREG($fd[2]);
        return $fd[0] == $name[0] && $fd[1] == $name[1] ? 0 : 10;
      }
      sub finish {
        my ($status) = @_;
        $SIG{INT} = "IGNORE"; $SIG{TERM} = "IGNORE";
        eval {
          if (defined($file) && defined(fileno($file)) && state() == 0 &&
              flock($file, LOCK_EX | LOCK_NB) && state() == 0) { unlink($path) or die "$!\n"; }
        };
        print STDERR "构建锁清理失败：$@" if $@;
        POSIX::_exit($status);
      }
      if ($op eq "acquire") {
        for my $entry ([SIGINT, 130], [SIGTERM, 143]) {
          my $status = $entry->[1];
          my $signum = $entry->[0];
          my $action = POSIX::SigAction->new(sub {
            if ($supervising) {
              if (defined($child_pid) && $child_pid > 0) {
                if (!kill($signum, $child_pid) && $! != ESRCH) { die "无法转发构建信号：$!\n"; }
              }
              return;
            }
            finish($status);
          }, POSIX::SigSet->new(), 0);
          $action->safe(1);
          POSIX::sigaction($entry->[0], $action) or die "无法注册构建锁信号：$!\n";
        }
        eval {
          my $permission_races = 0;
          while (1) {
            my @name = lstat($path);
            my $saw_existing = @name ? 1 : 0;
            if (@name) { die "构建锁必须是普通文件，禁止链接或特殊文件：$path\n" unless S_ISREG($name[2]); }
            elsif ($! != ENOENT) { die "无法读取构建锁：$!\n"; }
            sysopen($file, $path, O_RDWR | O_CREAT | O_NOFOLLOW | O_NONBLOCK, 0666) or do {
              my $open_errno = 0 + $!;
              my $open_err = "$!";
              if ($open_errno == EACCES) {
                my @existing = lstat($path);
                if (!@existing) {
                  if ($! == ENOENT) {
                    if ($saw_existing && $permission_races < 1) { $permission_races++; next; }
                    die "无法打开构建锁：$path：$open_err\n";
                  }
                  die "无法读取构建锁：$!\n";
                }
                die "构建锁必须是普通文件，禁止链接或特殊文件：$path\n" unless S_ISREG($existing[2]);
                sysopen($file, $path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK) or do {
                  if ($! == ENOENT) {
                    if ($permission_races < 1) { $permission_races++; next; }
                    die "无法打开构建锁：$path：$open_err\n";
                  }
                  die "构建锁必须是普通文件，禁止链接或特殊文件：$path\n" if $! == ELOOP || $! == EISDIR;
                  die "无法只读打开构建锁：$path：$!\n";
                };
              } else {
                die "构建锁必须是普通文件，禁止链接或特殊文件：$path\n" if $! == ELOOP || $! == EISDIR;
                die "无法打开构建锁：$path：$!\n";
              }
            };
            # 非权限失败后消失的路径清零计数；普通换名竞态仍按 state() 重试。
            $permission_races = 0;
            my $status = state();
            die "构建锁必须是普通文件，禁止链接或特殊文件：$path\n" if $status == 20;
            if ($status == 10) { close($file); next; }
            flock($file, LOCK_EX) or die "无法获取构建锁：$!\n";
            $status = state();
            die "构建锁必须是普通文件，禁止链接或特殊文件：$path\n" if $status == 20;
            if ($status == 10) { close($file); next; }
            POSIX::dup2(fileno($file), 9) >= 0 or die "无法保留构建锁 FD：$!\n";
            $^F = 9;
            open(my $pass, "<&=9") or die "无法读取构建锁 FD：$!\n";
            defined(fcntl($pass, F_SETFD, 0)) or die "无法继承构建锁 FD：$!\n";
            my $blocked = POSIX::SigSet->new(SIGINT, SIGTERM);
            POSIX::sigprocmask(SIG_BLOCK, $blocked) or die "无法暂缓构建信号：$!\n";
            $supervising = 1;
            $child_pid = fork();
            die "无法派生构建进程：$!\n" unless defined($child_pid);
            if ($child_pid == 0) {
              $SIG{INT} = "DEFAULT"; $SIG{TERM} = "DEFAULT";
              $ENV{_AGENTS_BUILD_LOCK_VERIFIED} = $$;
              POSIX::sigprocmask(SIG_UNBLOCK, $blocked) or POSIX::_exit(1);
              exec { $bash } $bash, $script, @args;
              print STDERR "无法执行构建脚本：$!\n";
              POSIX::_exit(1);
            }
            POSIX::sigprocmask(SIG_UNBLOCK, $blocked) or die "无法恢复构建信号：$!\n";
            while (1) {
              my $waited = waitpid($child_pid, 0);
              if ($waited == $child_pid) {
                my $result = $?;
                undef($child_pid);
                finish(WIFSIGNALED($result) ? 128 + WTERMSIG($result) : WEXITSTATUS($result));
              }
              next if $waited < 0 && $! == EINTR;
              die "无法等待构建进程：$!\n";
            }
          }
        };
        print STDERR $@ if $@;
        finish(1);
      }
      open($file, "<&=9") or die "无法读取构建锁 FD：$!\n";
      if ($op eq "verify") {
        exit 1 unless state() == 0 && flock($file, LOCK_EX | LOCK_NB) && state() == 0;
      } elsif ($op eq "release") {
        if (state() == 0 && flock($file, LOCK_EX | LOCK_NB) && state() == 0) {
          unlink($path) or die "无法移除构建锁：$!\n";
        }
      } else { die "未知锁操作\n"; }
    ' ${1+"$@"}
  elif command -v python3 >/dev/null 2>&1; then
    "$lock_runner" python3 -c '
import errno, fcntl, os, signal, stat, sys
op, path = sys.argv[1:3]
descriptor = None
child_pid = None
supervising = False
def state():
    try:
        named = os.lstat(path)
    except FileNotFoundError:
        return 10
    if not stat.S_ISREG(named.st_mode):
        return 20
    opened = os.fstat(descriptor)
    if not stat.S_ISREG(opened.st_mode):
        return 20
    return 0 if (opened.st_dev, opened.st_ino) == (named.st_dev, named.st_ino) else 10
def finish(status):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    try:
        if descriptor is not None and state() == 0:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                pass
            else:
                if state() == 0:
                    os.unlink(path)
    except OSError as error:
        print(f"构建锁清理失败：{error}", file=sys.stderr, flush=True)
    sys.exit(status)
if op == "acquire":
    def interrupted(signum, frame):
        if supervising:
            if child_pid is not None:
                try:
                    os.kill(child_pid, signum)
                except ProcessLookupError:
                    pass
            return
        finish(128 + signum)
    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, interrupted)
        signal.siginterrupt(signum, True)
    try:
        permission_races = 0
        while True:
            saw_existing = False
            try:
                named = os.lstat(path)
            except FileNotFoundError:
                pass
            else:
                saw_existing = True
                if not stat.S_ISREG(named.st_mode):
                    raise RuntimeError(f"构建锁必须是普通文件，禁止链接或特殊文件：{path}")
            try:
                descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o666)
            except OSError as error:
                if error.errno == errno.EACCES:
                    open_error = error
                    try:
                        existing = os.lstat(path)
                    except FileNotFoundError:
                        if saw_existing and permission_races < 1:
                            permission_races += 1
                            continue
                        raise RuntimeError(f"无法打开构建锁：{path}：{open_error}") from open_error
                    if not stat.S_ISREG(existing.st_mode):
                        raise RuntimeError(f"构建锁必须是普通文件，禁止链接或特殊文件：{path}") from error
                    try:
                        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    except FileNotFoundError:
                        if permission_races < 1:
                            permission_races += 1
                            continue
                        raise RuntimeError(f"无法打开构建锁：{path}：{open_error}") from open_error
                    except OSError as fallback_error:
                        if fallback_error.errno in (errno.ELOOP, errno.EISDIR):
                            raise RuntimeError(f"构建锁必须是普通文件，禁止链接或特殊文件：{path}") from fallback_error
                        raise RuntimeError(f"无法只读打开构建锁：{path}：{fallback_error}") from fallback_error
                else:
                    if error.errno in (errno.ELOOP, errno.EISDIR):
                        raise RuntimeError(f"构建锁必须是普通文件，禁止链接或特殊文件：{path}") from error
                    raise RuntimeError(f"无法打开构建锁：{path}：{error}") from error
            permission_races = 0
            status = state()
            if status == 20:
                raise RuntimeError(f"构建锁必须是普通文件，禁止链接或特殊文件：{path}")
            if status == 10:
                os.close(descriptor)
                descriptor = None
                continue
            fcntl.flock(descriptor, fcntl.LOCK_EX)
            status = state()
            if status == 20:
                raise RuntimeError(f"构建锁必须是普通文件，禁止链接或特殊文件：{path}")
            if status == 10:
                os.close(descriptor)
                descriptor = None
                continue
            os.dup2(descriptor, 9)
            os.set_inheritable(9, True)
            blocked = {signal.SIGINT, signal.SIGTERM}
            signal.pthread_sigmask(signal.SIG_BLOCK, blocked)
            supervising = True
            child_pid = os.fork()
            if child_pid == 0:
                signal.signal(signal.SIGINT, signal.SIG_DFL)
                signal.signal(signal.SIGTERM, signal.SIG_DFL)
                os.environ["_AGENTS_BUILD_LOCK_VERIFIED"] = str(os.getpid())
                signal.pthread_sigmask(signal.SIG_UNBLOCK, blocked)
                bash, script, *args = sys.argv[3:]
                try:
                    os.execv(bash, [bash, script, *args])
                except OSError as error:
                    print(f"无法执行构建脚本：{error}", file=sys.stderr, flush=True)
                    os._exit(1)
            signal.pthread_sigmask(signal.SIG_UNBLOCK, blocked)
            while True:
                try:
                    waited, result = os.waitpid(child_pid, 0)
                except InterruptedError:
                    continue
                if waited == child_pid:
                    child_pid = None
                    finish(128 + os.WTERMSIG(result) if os.WIFSIGNALED(result) else os.WEXITSTATUS(result))
    except (OSError, RuntimeError) as error:
        print(str(error), file=sys.stderr, flush=True)
        finish(1)
else:
    descriptor = 9
    if op == "verify":
        if state() != 0:
            sys.exit(1)
        try:
            fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit(1)
        sys.exit(0 if state() == 0 else 1)
    elif op == "release":
        if state() == 0:
            try:
                fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                sys.exit(0)
            if state() == 0:
                os.unlink(path)
    else:
        raise RuntimeError("未知锁操作")
    ' ${1+"$@"}
  else
    echo "构建锁需要 Perl 或 Python 3" >&2
    return 1
  fi
  return $?
}

release_build_lock() {
  local lock_status=0
  if [ "$LOCK_OPEN" = 1 ]; then
    build_lock release "$LOCK_FILE" || lock_status=$?
    exec 9>&-
    LOCK_OPEN=0
  fi
  return "$lock_status"
}

# 新产物用 link 原子排除任何已有目标，随后移除同 inode 的暂存名字。
atomic_create_file() {
  local create_mode=link create_status=0
  if command -v perl >/dev/null 2>&1; then
    perl -e '
      use Errno qw(EPERM ENOTSUP EXDEV ENOENT);
      use Fcntl qw(S_ISREG O_RDONLY O_NOFOLLOW O_NONBLOCK);
      use Time::HiRes ();
      use Digest::SHA ();
      my ($stage, $output, $expected_stage) = @ARGV;
      sub metadata {
        my @s = @_;
        return join(":", "file", @s[0, 1], sprintf("%04o", $s[2] & 07777), $s[7], sprintf("%.9f", $s[9]));
      }
      my @before = Time::HiRes::lstat($stage);
      die "暂存文件不是普通文件：$stage\n" unless @before && S_ISREG($before[2]);
      sysopen(my $in, $stage, O_RDONLY | O_NOFOLLOW | O_NONBLOCK) or die "无法安全读取暂存文件：$!\n";
      my @opened = Time::HiRes::stat($in);
      die "暂存文件已并发修改：$stage\n" unless S_ISREG($opened[2]) && metadata(@before) eq metadata(@opened);
      my $sha = Digest::SHA->new(256);
      while (1) {
        my $count = sysread($in, my $chunk, 65536);
        die "读取暂存失败：$!\n" unless defined($count);
        last unless $count; $sha->add($chunk);
      }
      my $actual = metadata(@opened) . ":" . $sha->hexdigest;
      my @after = Time::HiRes::lstat($stage);
      die "暂存文件已并发修改，未发布：$stage\n" unless @after && S_ISREG($after[2]) &&
        metadata(@after) eq metadata(@opened) && metadata(Time::HiRes::stat($in)) eq metadata(@opened) &&
        (!defined($expected_stage) || $expected_stage eq "" || $actual eq $expected_stage);
      close($in) or die "$!\n";
      if (!link($stage, $output)) {
        exit 42 if $! == EPERM || $! == ENOTSUP || $! == EXDEV;
        die "无法创建新产物：$output：$!\n";
      }
      my @linked_source = Time::HiRes::lstat($stage);
      if (!@linked_source && $! == ENOENT) { exit 0; }
      if (!@linked_source || !S_ISREG($linked_source[2]) || metadata(@linked_source) ne metadata(@opened)) {
        print STDERR "暂存名字在链接发布后已换主，未删除：$stage\n"; exit 44;
      }
      unlink($stage) or die "无法移除已发布的暂存名字：$stage：$!\n";
    ' "$1" "$2" "${3:-}" || create_status=$?
    [ "$create_status" = 42 ] || return "$create_status"
    create_mode=rename
  fi
  if ! command -v python3 >/dev/null 2>&1; then
    echo "无法安全创建新产物：需要 Python 3 提供原子排他 rename，禁止覆盖式降级：$2" >&2
    return 1
  fi
  python3 -c '
import ctypes, errno, os, sys
import hashlib, stat
mode, stage, output, *values = sys.argv[1:]
expected_stage = values[0] if values else ""
def metadata(info):
    return f"file:{info.st_dev}:{info.st_ino}:{stat.S_IMODE(info.st_mode):04o}:{info.st_size}:{info.st_mtime:.9f}"
def verify_stage():
    before = os.lstat(stage)
    if not stat.S_ISREG(before.st_mode): raise RuntimeError(f"暂存文件不是普通文件：{stage}")
    with os.fdopen(os.open(stage, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or metadata(opened) != metadata(before): raise RuntimeError(f"暂存文件已并发修改：{stage}")
        digest = hashlib.sha256()
        while True:
            chunk = stream.read(65536)
            if not chunk: break
            digest.update(chunk)
        after = os.lstat(stage)
        actual = metadata(opened) + ":" + digest.hexdigest()
        if (not stat.S_ISREG(after.st_mode) or metadata(after) != metadata(opened) or
                metadata(os.fstat(stream.fileno())) != metadata(opened) or (expected_stage and actual != expected_stage)):
            raise RuntimeError(f"暂存文件已并发修改，未发布：{stage}")
    return metadata(opened)
expected_metadata = verify_stage()
if mode == "link":
    try:
        os.link(stage, output)
    except OSError as error:
        if error.errno not in (errno.EPERM, errno.ENOTSUP, errno.EXDEV):
            raise
    else:
        try: linked_source = os.lstat(stage)
        except FileNotFoundError: sys.exit(0)
        if not stat.S_ISREG(linked_source.st_mode) or metadata(linked_source) != expected_metadata:
            print(f"暂存名字在链接发布后已换主，未删除：{stage}", file=sys.stderr); sys.exit(44)
        os.unlink(stage)
        sys.exit(0)
try:
    libc = ctypes.CDLL(None, use_errno=True)
except OSError:
    if sys.platform != "darwin":
        raise RuntimeError("无法加载原子排他 rename 接口，禁止覆盖式降级")
    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
if sys.platform.startswith("linux"):
    exclusive = getattr(libc, "renameat2", None)
    args = (-100, os.fsencode(stage), -100, os.fsencode(output), 1)
    types = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
elif sys.platform == "darwin":
    exclusive = getattr(libc, "renamex_np", None)
    if exclusive is None:
        libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        exclusive = getattr(libc, "renamex_np", None)
    args = (os.fsencode(stage), os.fsencode(output), 4)
    types = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
else:
    raise RuntimeError("系统不支持原子排他 rename，禁止覆盖式降级")
if exclusive is None:
    raise RuntimeError("libc 缺少原子排他 rename 接口，禁止覆盖式降级")
exclusive.argtypes = types
exclusive.restype = ctypes.c_int
verify_stage()
ctypes.set_errno(0)
if exclusive(*args) != 0:
    number = ctypes.get_errno()
    if number in (errno.ENOSYS, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EINVAL):
        raise RuntimeError(f"系统不支持原子排他 rename：{os.strerror(number)}；禁止覆盖式降级")
    raise OSError(number, os.strerror(number), output)
  ' "$create_mode" "$1" "$2" "${3:-}"
  return $?
}

# 在同一解释器内核验后立即删除或恢复；lstat 不跟随符号链接。
# mtime 保留亚秒精度，身份同时包含权限位，避免回滚还原并发收紧的权限。
# POSIX 没有按 inode 条件执行 rename/unlink 的接口，终检与操作之间仍有最小系统调用间隙。
owned_file() {
  if command -v perl >/dev/null 2>&1; then
    perl -e '
      use Fcntl qw(S_ISREG S_ISLNK O_RDONLY O_NOFOLLOW O_NONBLOCK);
      use Time::HiRes ();
      use File::Compare ();
      use Digest::SHA ();
      use Errno qw(ENOENT);
      sub mismatch { print STDERR "核验失败：$_[0]\n"; exit 10; }
      sub identity {
        my @s = @_;
        mismatch("不是普通文件或路径已消失") unless @s && S_ISREG($s[2]);
        return join(":", @s[0, 1], sprintf("%04o", $s[2] & 07777), $s[7], sprintf("%.9f", $s[9]));
      }
      sub saved_state {
        my ($path) = @_;
        my @s = Time::HiRes::lstat($path);
        if (!@s) { mismatch("备份已消失") if $! == ENOENT; mismatch("无法读取目标状态：$path：$!"); }
        if (S_ISLNK($s[2])) {
          my $link = readlink($path); mismatch("无法读取链接：$path：$!") unless defined($link);
          return "symlink:" . unpack("H*", $link);
        }
        mismatch("目标必须为普通文件，禁止目录或特殊文件：$path") unless S_ISREG($s[2]);
        my $id = join(":", "file", @s[0, 1], sprintf("%04o", $s[2] & 07777), $s[7], sprintf("%.9f", $s[9]));
        sysopen(my $fh, $path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK) or mismatch("无法安全读取目标：$path：$!");
        my @opened = Time::HiRes::stat($fh);
        mismatch("目标已并发修改，未改动：$path") unless @opened && S_ISREG($opened[2]) &&
          join(":", "file", @opened[0, 1], sprintf("%04o", $opened[2] & 07777), $opened[7], sprintf("%.9f", $opened[9])) eq $id;
        my $sha = Digest::SHA->new(256);
        while (1) {
          my $count = sysread($fh, my $chunk, 65536);
          mismatch("读取快照失败：$!") unless defined($count);
          last if $count == 0;
          $sha->add($chunk);
        }
        my $digest = $sha->hexdigest;
        close($fh) or mismatch("无法关闭目标读取：$path：$!");
        my @after = Time::HiRes::lstat($path);
        mismatch("目标已并发修改，未改动：$path") unless @after && S_ISREG($after[2]) &&
          join(":", "file", @after[0, 1], sprintf("%04o", $after[2] & 07777), $after[7], sprintf("%.9f", $after[9])) eq $id;
        return $id . ":" . $digest;
      }
      my ($op, $path, $expected, $rendered, $backup, $expected_backup, $expected_backup_owner) = @ARGV;
      sub backup_owner_matches {
        return 1 unless defined($expected_backup_owner);
        my @s = Time::HiRes::lstat($backup);
        return @s && "$s[0]:$s[1]" eq $expected_backup_owner;
      }
      if ($op ne "identity" && $op ne "matches" && $op ne "unlink" && $op ne "restore") { print STDERR "未知文件操作\n"; exit 2; }
      my $id = identity(Time::HiRes::lstat($path));
      if ($op eq "identity") { print $id; exit 0; }
      mismatch("文件身份已改变") unless $id eq $expected;
      exit 0 if $op eq "matches";
      sysopen(my $file, $path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK) or mismatch("无法安全读取文件：$!");
      binmode($file);
      mismatch("文件身份已改变") unless identity(Time::HiRes::stat($file)) eq $expected;
      mismatch("文件内容已改变或读取失败") unless File::Compare::compare($file, $rendered) == 0;
      mismatch("文件身份已改变") unless identity(Time::HiRes::lstat($path)) eq $expected;
      if ($op eq "restore") {
        mismatch("备份身份或内容已改变") unless backup_owner_matches() && defined($expected_backup) &&
          saved_state($backup) eq $expected_backup && backup_owner_matches();
        mismatch("文件身份已改变") unless identity(Time::HiRes::lstat($path)) eq $expected;
        rename($backup, $path) or do { print STDERR "恢复失败：$!\n"; exit 20; };
      } else {
        unlink($path) or do { print STDERR "删除失败：$!\n"; exit 20; };
      }
    ' ${1+"$@"}
  elif command -v python3 >/dev/null 2>&1; then
    python3 -c '
import hashlib, os, stat, sys
def mismatch(message):
    print(f"核验失败：{message}", file=sys.stderr)
    sys.exit(10)
def identity(info):
    if not stat.S_ISREG(info.st_mode):
        mismatch("不是普通文件")
    return f"{info.st_dev}:{info.st_ino}:{stat.S_IMODE(info.st_mode):04o}:{info.st_size}:{info.st_mtime:.9f}"
def saved_state(path):
    try:
        try:
            item = os.lstat(path)
        except FileNotFoundError:
            mismatch("备份已消失")
        else:
            if stat.S_ISLNK(item.st_mode):
                current = "symlink:" + os.fsencode(os.readlink(path)).hex()
            elif stat.S_ISREG(item.st_mode):
                def identity(value):
                    return f"file:{value.st_dev}:{value.st_ino}:{stat.S_IMODE(value.st_mode):04o}:{value.st_size}:{value.st_mtime:.9f}"
                current = identity(item)
                with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                    opened = os.fstat(stream.fileno())
                    if not stat.S_ISREG(opened.st_mode) or identity(opened) != current:
                        mismatch(f"目标已并发修改，未改动：{path}")
                    digest = hashlib.sha256()
                    while True:
                        chunk = stream.read(65536)
                        if not chunk:
                            break
                        digest.update(chunk)
                after = os.lstat(path)
                if not stat.S_ISREG(after.st_mode) or identity(after) != current:
                    mismatch(f"目标已并发修改，未改动：{path}")
                current += ":" + digest.hexdigest()
            else:
                mismatch(f"目标必须为普通文件，禁止目录或特殊文件：{path}")
        return current
    except (OSError, ValueError) as error:
        mismatch(f"无法安全读取备份：{error}")
op, path = sys.argv[1:3]
if op not in ("identity", "matches", "unlink", "restore"):
    print("未知文件操作", file=sys.stderr)
    sys.exit(2)
try:
    current = identity(os.lstat(path))
    if op == "identity":
        print(current, end="")
        sys.exit(0)
    if op == "matches":
        if current != sys.argv[3]: mismatch("文件身份已改变")
        sys.exit(0)
    expected, rendered = sys.argv[3:5]
    if current != expected:
        mismatch("文件身份已改变")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as file, open(rendered, "rb") as source:
        if identity(os.fstat(file.fileno())) != expected:
            mismatch("文件身份已改变")
        while True:
            left, right = file.read(65536), source.read(65536)
            if left != right:
                mismatch("文件内容已改变")
            if not left:
                break
    if identity(os.lstat(path)) != expected:
        mismatch("文件身份已改变")
except OSError as error:
    mismatch(f"无法安全读取文件：{error}")
try:
    if op == "restore":
        def backup_owner_matches():
            if len(sys.argv) < 8: return True
            try: item = os.lstat(sys.argv[5])
            except OSError: return False
            return f"{item.st_dev}:{item.st_ino}" == sys.argv[7]
        if len(sys.argv) < 7 or not backup_owner_matches() or saved_state(sys.argv[5]) != sys.argv[6] or not backup_owner_matches():
            mismatch("备份身份或内容已改变")
        try:
            final_identity = identity(os.lstat(path))
        except OSError as error:
            mismatch(f"目标已消失或无法核验：{error}")
        if final_identity != expected:
            mismatch("文件身份已改变")
        os.replace(sys.argv[5], path)
    else:
        os.unlink(path)
except OSError as error:
    operation = "恢复" if op == "restore" else "删除"
    print(f"{operation}失败：{error}", file=sys.stderr)
    sys.exit(20)
    ' ${1+"$@"}
  else
    echo "无法校验文件身份：需要 Perl 或 Python 3" >&2
    return 1
  fi
  return $?
}
build_file_state() {
  if command -v perl >/dev/null 2>&1; then
    perl -e '
      use Fcntl qw(S_ISREG S_ISLNK O_RDONLY O_WRONLY O_CREAT O_EXCL O_NOFOLLOW O_NONBLOCK);
      use Digest::SHA ();
      use Errno qw(ENOENT EEXIST);
      use Time::HiRes ();
      my ($op, $path, $src, $expected, $extra) = @ARGV;
      sub object_id { my @s = @_; return @s ? "$s[0]:$s[1]" : ""; }
      sub metadata {
        my @s = @_;
        return join(":", "file", @s[0, 1], sprintf("%04o", $s[2] & 07777), $s[7], sprintf("%.9f", $s[9]));
      }
      sub state {
        my ($check) = @_; $check = $path unless defined($check);
        my @s = Time::HiRes::lstat($check);
        if (!@s) { return "missing" if $! == ENOENT; die "无法读取目标状态：$check：$!\n"; }
        if (S_ISLNK($s[2])) {
          my $link = readlink($check); die "无法读取链接：$check：$!\n" unless defined($link);
          return "symlink:" . unpack("H*", $link);
        }
        die "目标必须为普通文件，禁止目录或特殊文件：$check\n" unless S_ISREG($s[2]);
        sysopen(my $in, $check, O_RDONLY | O_NOFOLLOW | O_NONBLOCK) or die "无法安全读取目标：$check：$!\n";
        my @opened = Time::HiRes::stat($in);
        die "目标已并发修改，未改动：$check\n" unless @opened && S_ISREG($opened[2]) && metadata(@opened) eq metadata(@s);
        my $sha = Digest::SHA->new(256);
        while (1) {
          my $count = sysread($in, my $chunk, 65536);
          die "读取失败：$check：$!\n" unless defined($count);
          last unless $count; $sha->add($chunk);
        }
        die "目标已并发修改，未改动：$check\n" unless metadata(Time::HiRes::stat($in)) eq metadata(@s);
        close($in) or die "关闭读取失败：$!\n";
        my @after = Time::HiRes::lstat($check);
        die "目标已并发修改，未改动：$check\n" unless @after && S_ISREG($after[2]) && metadata(@after) eq metadata(@s);
        return metadata(@s) . ":" . $sha->hexdigest;
      }
      sub write_bytes {
        my ($in, $out) = @_;
        my $sha = Digest::SHA->new(256);
        while (1) {
          my $count = sysread($in, my $chunk, 65536);
          die "读取复制源失败：$!\n" unless defined($count);
          last unless $count; $sha->add($chunk);
          my $offset = 0;
          while ($offset < $count) {
            my $written = syswrite($out, $chunk, $count - $offset, $offset);
            die "写入失败：$!\n" unless defined($written) && $written > 0;
            $offset += $written;
          }
        }
        return $sha->hexdigest;
      }
      if ($op eq "discard") {
        my @s = Time::HiRes::lstat($path);
        exit 0 if !@s && $! == ENOENT;
        my $valid = eval { @s && (S_ISREG($s[2]) || S_ISLNK($s[2])) && object_id(@s) eq $expected &&
          (length($src) ? state() eq $src : S_ISREG($s[2])); };
        if (!$valid || object_id(Time::HiRes::lstat($path)) ne $expected) {
          print STDERR "清理对象已换主或被修改，未删除：$path\n"; exit 10;
        }
        unlink($path) or die "清理失败：$path：$!\n"; exit 0;
      }
      if ($op eq "prepare") {
        my $prefix = $path;
        my ($out, $owner, $proof, @finished);
        my $ok = eval {
          my $allocated = 0;
          for (1..100) {
            $path = $prefix . "." . $$ . "." . int(rand(1000000000));
            if (sysopen($out, $path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_NONBLOCK, 0600)) {
              $owner = object_id(Time::HiRes::stat($out)); $allocated = 1; last;
            }
            next if $! == EEXIST; die "排他创建暂存文件失败：$!\n";
          }
          die "无法分配唯一暂存文件\n" unless $allocated;
          sysopen(my $in, $src, O_RDONLY | O_NOFOLLOW | O_NONBLOCK) or die "无法读取渲染文件：$!\n";
          die "渲染文件不是普通文件\n" unless S_ISREG((stat($in))[2]);
          my $digest = write_bytes($in, $out); close($in) or die "$!\n";
          chmod(oct($expected), $out) or die "暂存权限设置失败：$!\n";
          @finished = Time::HiRes::stat($out);
          $proof = metadata(@finished) . ":" . $digest;
          close($out) or die "$!\n"; undef($out);
          die "暂存文件已并发修改：$path\n" unless state() eq $proof;
          print "$path\n$proof\n" . substr(metadata(@finished), 5) . "\n$owner"; 1;
        };
        if (!$ok) {
          my $failure = $@;
          eval {
            my @now = Time::HiRes::lstat($path);
            if (defined($owner) && @now && S_ISREG($now[2]) && object_id(@now) eq $owner &&
                (defined($out) || (defined($proof) && state() eq $proof))) { unlink($path); }
          };
          close($out) if defined($owner) && defined($out);
          die "安全准备暂存失败，未改动外部路径：$path：$failure";
        }
        exit 0;
      }
      my $current = state();
      if ($op eq "backup") {
        die "备份前产物已并发修改，未改动：$path\n" unless $current eq $expected;
        my $prefix = $src;
        my ($out, $owner, @created);
        my $ok = eval {
          my $allocated = 0;
          for (1..100) {
            $src = $prefix . "." . $$ . "." . int(rand(1000000000));
            if ($expected =~ /^symlink:(.*)$/) {
              if (symlink(pack("H*", $1), $src)) {
                # POSIX symlink(2)/symlinkat(2) 不返回描述符；紧邻 lstat+readlink 是最小系统调用间隙。
                my $link = pack("H*", $1);
                @created = Time::HiRes::lstat($src);
                die "链接备份创建后已换主，未改动：$src\n" unless @created && S_ISLNK($created[2]) &&
                  $created[4] == $> && defined(readlink($src)) && readlink($src) eq $link;
                $allocated = 1; last;
              }
            } else {
              if (sysopen($out, $src, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_NONBLOCK, 0600)) {
                @created = Time::HiRes::stat($out); $allocated = 1; last;
              }
            }
            next if $! == EEXIST;
            die "排他创建备份失败：$!\n";
          }
          die "无法分配唯一备份文件\n" unless $allocated;
          $owner = object_id(@created);
          if ($expected =~ /^file:/) {
            sysopen(my $in, $path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK) or die "无法安全读取备份源：$!\n";
            my @opened = Time::HiRes::stat($in);
            my @wanted = split(/:/, $expected);
            die "备份源已并发修改\n" unless S_ISREG($opened[2]) && metadata(@opened) eq join(":", @wanted[0..5]);
            my $digest = write_bytes($in, $out);
            die "备份源已并发修改\n" unless metadata(Time::HiRes::stat($in)) eq metadata(@opened) && $digest eq $wanted[6];
            close($in) or die "$!\n";
            chmod($opened[2] & 07777, $out) or die "备份权限恢复失败：$!\n";
            Time::HiRes::utime($opened[8], $opened[9], $out) or die "备份时间恢复失败：$!\n";
            @created = Time::HiRes::stat($out);
            die "备份时间精度异常\n" unless abs($created[9] - $opened[9]) <= 1e-6;
            close($out) or die "关闭备份失败：$!\n"; undef($out);
          }
          die "备份源已并发修改\n" unless state() eq $expected;
          my $backup_state = state($src);
          my @wanted = split(/:/, $expected); my @saved = split(/:/, $backup_state);
          my $valid = $expected =~ /^symlink:/ ? $backup_state eq $expected :
            @wanted == 7 && @saved == 7 && $saved[0] eq "file" &&
            $wanted[3] eq $saved[3] && $wanted[4] eq $saved[4] && $wanted[6] eq $saved[6] &&
            join(":", @saved[1, 2]) eq $owner && $saved[5] eq sprintf("%.9f", $created[9]);
          die "备份文件校验失败，未改动：$src\n" unless $valid && object_id(Time::HiRes::lstat($src)) eq $owner;
          print "$src\n$backup_state\n$owner"; 1;
        };
        if (!$ok) {
          my $failure = $@;
          if (defined($owner)) {
            eval {
              my @now = Time::HiRes::lstat($src);
              my $ours = @now && object_id(@now) eq $owner;
              if ($expected =~ /^symlink:/) { $ours &&= S_ISLNK($now[2]) && state($src) eq $expected; }
              elsif (defined($out)) { $ours &&= S_ISREG($now[2]) && object_id(Time::HiRes::stat($out)) eq $owner; }
              else { $ours &&= S_ISREG($now[2]) && state($src) eq metadata(@created) . ":" . (split(/:/, $expected))[6]; }
              unlink($src) if $ours;
            };
          }
          close($out) if defined($owner) && defined($out);
          die "备份文件校验失败，未改动：$src：$failure";
        }
        exit 0;
      }
      if ($op eq "state") { print $current; exit 0; }
      die "未知构建状态操作\n" unless $op eq "commit";
      my $stage_state = state($src);
      die "暂存文件已并发修改，未发布：$src\n" unless $stage_state =~ /^file:/ && defined($extra) && $stage_state eq $extra;
      die "目标已并发修改，未改动：$path\n" unless state() eq $expected;
      die "提交目标不是已有普通文件或授权链接：$path\n" unless $current =~ /^(file|symlink):/;
      my @stage_after = Time::HiRes::lstat($src);
      die "暂存文件已并发修改，未发布：$src\n" unless @stage_after && S_ISREG($stage_after[2]) &&
        metadata(@stage_after) eq substr($stage_state, 0, rindex($stage_state, ":"));
      rename($src, $path) or die "原子提交失败：$path：$!\n";
    ' ${1+"$@"}
  elif command -v python3 >/dev/null 2>&1; then
    python3 -c '
import hashlib, os, secrets, stat, sys
op, path, *rest = sys.argv[1:]
def object_id(info): return f"{info.st_dev}:{info.st_ino}"
def metadata(info):
    return f"file:{info.st_dev}:{info.st_ino}:{stat.S_IMODE(info.st_mode):04o}:{info.st_size}:{info.st_mtime:.9f}"
def state(path):
    try: item = os.lstat(path)
    except FileNotFoundError: return "missing"
    if stat.S_ISLNK(item.st_mode): return "symlink:" + os.fsencode(os.readlink(path)).hex()
    if not stat.S_ISREG(item.st_mode): raise RuntimeError(f"目标必须为普通文件，禁止目录或特殊文件：{path}")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or metadata(opened) != metadata(item):
            raise RuntimeError(f"目标已并发修改，未改动：{path}")
        digest = hashlib.sha256()
        while True:
            chunk = stream.read(65536)
            if not chunk: break
            digest.update(chunk)
        if metadata(os.fstat(stream.fileno())) != metadata(item): raise RuntimeError(f"目标已并发修改，未改动：{path}")
    after = os.lstat(path)
    if not stat.S_ISREG(after.st_mode) or metadata(after) != metadata(item): raise RuntimeError(f"目标已并发修改，未改动：{path}")
    return metadata(item) + ":" + digest.hexdigest()
def copy_bytes(stream, out):
    digest = hashlib.sha256()
    while True:
        chunk = stream.read(65536)
        if not chunk: break
        digest.update(chunk); out.write(chunk)
    out.flush()
    return digest.hexdigest()
if op == "discard":
    expected_state, expected_owner = rest
    try:
        item = os.lstat(path)
        valid = ((stat.S_ISREG(item.st_mode) or stat.S_ISLNK(item.st_mode)) and object_id(item) == expected_owner and
                 (state(path) == expected_state if expected_state else stat.S_ISREG(item.st_mode)))
        valid = valid and object_id(os.lstat(path)) == expected_owner
    except FileNotFoundError: sys.exit(0)
    except (OSError, RuntimeError): valid = False
    if not valid:
        print(f"清理对象已换主或被修改，未删除：{path}", file=sys.stderr); sys.exit(10)
    os.unlink(path); sys.exit(0)
if op == "prepare":
    src, mode = rest
    prefix, owner, out, proof = path, None, None, None
    try:
        for attempt in range(100):
            path = prefix + "." + str(os.getpid()) + "." + secrets.token_hex(8)
            try: out = os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), "wb")
            except FileExistsError: continue
            owner = object_id(os.fstat(out.fileno())); break
        else: raise RuntimeError("无法分配唯一暂存文件")
        with os.fdopen(os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode): raise RuntimeError("渲染文件不是普通文件")
            digest = copy_bytes(stream, out)
        os.chmod(out.fileno(), int(mode, 8))
        finished = os.fstat(out.fileno())
        proof = metadata(finished) + ":" + digest
        out.close(); out = None
        if state(path) != proof: raise RuntimeError(f"暂存文件已并发修改：{path}")
        sys.stdout.write(path + "\n" + proof + "\n" + metadata(finished)[5:] + "\n" + owner)
    except BaseException as error:
        try:
            now = os.lstat(path)
            if owner is not None and stat.S_ISREG(now.st_mode) and object_id(now) == owner and (out is not None or (proof is not None and state(path) == proof)): os.unlink(path)
        except (OSError, RuntimeError): pass
        if out is not None: out.close()
        raise RuntimeError(f"安全准备暂存失败，未改动外部路径：{path}：{error}") from error
    sys.exit(0)
current = state(path)
if op == "backup":
    prefix, expected = rest
    if current != expected: raise RuntimeError(f"备份前产物已并发修改，未改动：{path}")
    owner = None
    out = None
    src = prefix
    try:
        for attempt in range(100):
            src = prefix + "." + str(os.getpid()) + "." + secrets.token_hex(8)
            try:
                if expected.startswith("symlink:"):
                    os.symlink(os.fsdecode(bytes.fromhex(expected[8:])), src)
                    # POSIX symlink(2)/symlinkat(2) 不返回描述符，以下紧邻校验是最小间隙。
                    created = os.lstat(src)
                    if not stat.S_ISLNK(created.st_mode) or created.st_uid != os.geteuid() or os.fsencode(os.readlink(src)) != bytes.fromhex(expected[8:]):
                        raise RuntimeError(f"链接备份创建后已换主，未改动：{src}")
                else:
                    out = os.fdopen(os.open(src, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600), "wb")
                    created = os.fstat(out.fileno())
            except FileExistsError: continue
            owner = object_id(created)
            break
        else: raise RuntimeError("无法分配唯一备份文件")
        if expected.startswith("file:"):
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
                opened = os.fstat(stream.fileno())
                wanted = expected.split(":")
                if not stat.S_ISREG(opened.st_mode) or metadata(opened) != ":".join(wanted[:6]): raise RuntimeError("备份源已并发修改")
                digest = copy_bytes(stream, out)
                if metadata(os.fstat(stream.fileno())) != metadata(opened) or digest != wanted[6]: raise RuntimeError("备份源已并发修改")
            os.chmod(out.fileno(), stat.S_IMODE(opened.st_mode))
            os.utime(out.fileno(), ns=(opened.st_atime_ns, opened.st_mtime_ns))
            created = os.fstat(out.fileno())
            if abs(created.st_mtime - opened.st_mtime) > 1e-6: raise RuntimeError("备份时间精度异常")
            out.close(); out = None
        if state(path) != expected: raise RuntimeError("备份源已并发修改")
        backup_state = state(src)
        wanted, saved = expected.split(":"), backup_state.split(":")
        valid = (backup_state == expected if expected.startswith("symlink:") else
                 len(wanted) == len(saved) == 7 and saved[0] == "file" and
                 all(wanted[index] == saved[index] for index in (3, 4, 6)) and
                 ":".join(saved[1:3]) == owner and saved[5] == f"{created.st_mtime:.9f}")
        if not valid or object_id(os.lstat(src)) != owner: raise RuntimeError("备份文件校验失败")
        sys.stdout.write(src + "\n" + backup_state + "\n" + owner)
    except BaseException as error:
        try:
            if owner is not None:
                now = os.lstat(src)
                ours = object_id(now) == owner
                if expected.startswith("symlink:"): ours = ours and stat.S_ISLNK(now.st_mode) and state(src) == expected
                elif out is not None: ours = ours and stat.S_ISREG(now.st_mode) and object_id(os.fstat(out.fileno())) == owner
                else: ours = ours and stat.S_ISREG(now.st_mode) and state(src) == metadata(created) + ":" + expected.split(":")[6]
                if ours: os.unlink(src)
        except (OSError, RuntimeError): pass
        if out is not None: out.close()
        raise RuntimeError(f"备份文件校验失败，未改动：{src}：{error}") from error
    sys.exit(0)
if op == "state": sys.stdout.write(current); sys.exit(0)
if op != "commit": raise RuntimeError("未知构建状态操作")
src, expected, expected_stage = rest
stage_state = state(src)
if not stage_state.startswith("file:") or stage_state != expected_stage: raise RuntimeError(f"暂存文件已并发修改，未发布：{src}")
if state(path) != expected: raise RuntimeError(f"目标已并发修改，未改动：{path}")
if not current.startswith(("file:", "symlink:")): raise RuntimeError(f"提交目标不是已有普通文件或授权链接：{path}")
item = os.lstat(src)
if not stat.S_ISREG(item.st_mode) or metadata(item) != stage_state.rsplit(":", 1)[0]: raise RuntimeError(f"暂存文件已并发修改，未发布：{src}")
os.replace(src, path)
    ' ${1+"$@"}
  else
    echo "构建状态校验需要 Perl 或 Python 3" >&2
    return 1
  fi
  return $?
}

output_state() { build_file_state state "$1"; }

read_link() {
  local result
  result="$(readlink "$1" && printf x)" || return
  result="${result%x}"
  printf '%s' "${result%$'\n'}"
}
SCRIPT_SOURCE="${BASH_SOURCE[0]}"
reject_newlines SCRIPT_SOURCE "$SCRIPT_SOURCE"
reject_newlines PWD "$PWD"
reject_newlines TMPDIR "${TMPDIR:-}"
case "$SCRIPT_SOURCE" in
  */*) SCRIPT_PARENT="${SCRIPT_SOURCE%/*}"; SCRIPT_PARENT="${SCRIPT_PARENT:-/}" ;;
  *) SCRIPT_PARENT=. ;;
esac
# 助手回传的脚本路径已为绝对物理父目录，持锁的早期阶段不再派生 cd 子进程。
if [ "$LOCK_TOKEN" = "$$" ] && [[ "$SCRIPT_PARENT" == /* ]]; then
  SCRIPT_DIR="$SCRIPT_PARENT"
else
  capture_path SCRIPT_DIR physical_dir "$SCRIPT_PARENT"
fi
STATUS=0
TMP_DIR=""
STAGED=()
STAGED_IDS=()
STAGED_OBJECT_IDS=()
STAGED_STATES=()
BACKUPS=()
BACKUP_FILE_STATES=()
BACKUP_OBJECT_IDS=()
OUTPUTS=()
RENDERED=()
PUBLISH_IN_PROGRESS=0
published=0
LOCK_FILE="$SCRIPT_DIR/.AGENTS-build.lock"
LOCK_OPEN=0
if [ "$LOCK_TOKEN" = "$$" ]; then LOCK_OPEN=1; fi
cleanup() {
  local status="${1:-$?}" path j k owned_status rollback_failed=0
  # 回滚期间忽略重复信号，避免恢复一半时再次退出。
  trap - EXIT
  trap '' INT TERM
  if [ "$PUBLISH_IN_PROGRESS" = 1 ]; then
    for ((j = published - 1; j >= 0; j--)); do
      owned_status=0
      if [ -n "${BACKUPS[$j]}" ]; then
        owned_file restore "${OUTPUTS[$j]}" "${STAGED_IDS[$j]}" "${RENDERED[$j]}" "${BACKUPS[$j]}" "${BACKUP_FILE_STATES[$j]}" "${BACKUP_OBJECT_IDS[$j]}" || owned_status=$?
        if [ "$owned_status" != 0 ]; then
          rollback_failed=1
          if [ "$owned_status" = 10 ]; then
            echo "回滚产物身份或内容已改变，未覆盖并发文件：${OUTPUTS[$j]}（保留备份：${BACKUPS[$j]} -> ${OUTPUTS[$j]}）" >&2
          else
            echo "回滚失败，请手动恢复：${BACKUPS[$j]} -> ${OUTPUTS[$j]}" >&2
          fi
        fi
      else
        owned_file unlink "${OUTPUTS[$j]}" "${STAGED_IDS[$j]}" "${RENDERED[$j]}" || owned_status=$?
        if [ "$owned_status" != 0 ]; then
          rollback_failed=1
          if [ "$owned_status" = 10 ]; then
            echo "回滚新产物已被其他进程修改，未删除：${OUTPUTS[$j]}" >&2
          else
            echo "回滚新产物失败：${OUTPUTS[$j]}" >&2
          fi
        fi
      fi
    done
    if [ "$rollback_failed" = 1 ]; then
      echo "请按上方备份路径人工核查或恢复；保留渲染暂存目录：$TMP_DIR" >&2
      release_build_lock || echo "释放构建锁失败：$LOCK_FILE" >&2
      exit 1
    fi
    PUBLISH_IN_PROGRESS=0
  fi
  if [ -n "$TMP_DIR" ]; then rm -rf "$TMP_DIR"; fi
  for ((k = 0; k < ${#STAGED[@]}; k++)); do
    build_file_state discard "${STAGED[$k]}" "${STAGED_STATES[$k]:-}" "${STAGED_OBJECT_IDS[$k]}" || status=1
  done
  for ((k = 0; k < ${#BACKUPS[@]}; k++)); do
    [ -z "${BACKUPS[$k]}" ] || build_file_state discard "${BACKUPS[$k]}" "${BACKUP_FILE_STATES[$k]}" "${BACKUP_OBJECT_IDS[$k]}" || status=1
  done
  if ! release_build_lock; then
    echo "释放构建锁失败：$LOCK_FILE" >&2
    status=1
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'cleanup 130' INT
trap 'cleanup 143' TERM

# 先接管继承的锁及所有退出路径，再执行参数和环境校验。
if [ "$LOCK_OPEN" = 1 ]; then
  build_lock verify "$LOCK_FILE" || die "继承的构建锁无效：$LOCK_FILE"
fi
[ -z "$early_signal" ] || exit "$early_signal"

MAX_BYTES="${AGENTS_MAX_BYTES-20480}"
[[ "$MAX_BYTES" =~ ^[1-9][0-9]*$ ]] || { echo "AGENTS_MAX_BYTES 必须为正整数" >&2; exit 1; }
CHECK_ONLY=0
PLATFORMS=()

usage() {
  cat <<'EOF'
用法：
  bash build.sh [选项] [平台...]

平台为 src/platform/ 下的目录名（linux、mac、openclaw、windows），默认生成全部平台。

选项：
  --check      校验产物同步与大小，不修改根目录 AGENTS-*.md（会使用临时目录暂存渲染结果）
  -h, --help   显示帮助

环境变量：
  AGENTS_MAX_BYTES   单个 AGENTS-*.md 的字节上限，默认 20480
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --check) CHECK_ONLY=1 ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "未知参数：$1" >&2; usage >&2; exit 1 ;;
    *)
      platform="$1"
      while [[ "$platform" == */ ]]; do platform="${platform%/}"; done
      [[ "$platform" =~ ^[a-z0-9_-]+$ ]] || { echo "非法平台名：$1" >&2; exit 1; }
      duplicate=0
      for selected in ${PLATFORMS[@]+"${PLATFORMS[@]}"}; do
        if [ "$selected" = "$platform" ]; then duplicate=1; break; fi
      done
      if [ "$duplicate" = 0 ]; then PLATFORMS+=("$platform"); fi ;;
  esac
  shift
done


# 写模式先完成同 PID 加锁再解析源目录；重执行标记只认本 PID 与已验证的 FD 9。
if [ "$CHECK_ONLY" = 0 ]; then
  if [ "$LOCK_OPEN" != 1 ]; then
    build_lock acquire "$LOCK_FILE" "$BASH" "$SCRIPT_DIR/${SCRIPT_SOURCE##*/}" ${ORIG_ARGS[@]+"${ORIG_ARGS[@]}"}
    die "无法启动构建锁助手"
  fi
fi
unset LOCK_TOKEN
capture_path SRC_DIR physical_dir "$SCRIPT_DIR/src"
capture_path PLATFORM_DIR physical_dir "$SRC_DIR/platform"

if [ "${#PLATFORMS[@]}" -eq 0 ]; then
  for dir in "$PLATFORM_DIR"/*/; do
    [ -d "$dir" ] || continue
    [ -f "$dir/manifest.txt" ] || { echo "缺少清单：$dir/manifest.txt" >&2; exit 1; }
    dir="${dir%/}"
    reject_newlines 平台目录 "$dir"
    platform_name="${dir##*/}"
    capture_path dir physical_dir "$dir"
    PLATFORMS+=("$platform_name")
  done
  for output in "$SCRIPT_DIR"/AGENTS-*.md; do
    [ -e "$output" ] || [ -L "$output" ] || continue
    name="${output##*/AGENTS-}"; name="${name%.md}"
    [[ "$name" =~ ^[A-Z0-9_-]+$ ]] || { echo "孤立产物（平台名必须大写）：$output" >&2; exit 1; }
    platform="$(printf '%s' "$name" | tr '[:upper:]' '[:lower:]')"
    [ -f "$PLATFORM_DIR/$platform/manifest.txt" ] || { echo "孤立产物：$output" >&2; exit 1; }
  done
fi

if [ "${#PLATFORMS[@]}" -eq 0 ]; then
  echo "未在 $PLATFORM_DIR 下找到任何平台清单（manifest.txt）" >&2
  exit 1
fi

# 输出单个模块正文：去掉 CR、仅供源文件校验用的 markdownlint 指令以及首尾空行。
render_module() {
  awk '
    { sub(/\r$/, "") }
    NR == 1 && /^<!-- markdownlint-disable-file MD041 -->$/ { next }
    { lines[++n] = $0 }
    END {
      s = 1; while (s <= n && lines[s] ~ /^[[:space:]]*$/) s++
      e = n; while (e >= s && lines[e] ~ /^[[:space:]]*$/) e--
      for (i = s; i <= e; i++) print lines[i]
    }
  ' "$1" || return 1
}

# 物理解析父目录和最终文件链接，禁止模块越出 src，兼容 macOS。
resolve_module() {
  local path="$SRC_DIR/$1" parent link jumps=0
  while :; do
    reject_newlines 模块路径 "$path"
    parent="${path%/*}"
    capture_path parent physical_dir "${parent:-/}" || return 1
    path="${parent%/}/${path##*/}"
    case "$path" in "$SRC_DIR/"*) ;; *) echo "模块路径逃逸 src：$1 -> $path" >&2; return 1 ;; esac
    if [ ! -L "$path" ]; then
      [ -f "$path" ] || { echo "模块不是有效普通文件：$path" >&2; return 1; }
      printf '%s' "$path" || return 1
      return 0
    fi
    jumps=$((jumps + 1))
    [ "$jumps" -le 40 ] || { echo "模块链接循环：$1" >&2; return 1; }
    capture_path link read_link "$path" || return 1
    case "$link" in /*) path="$link" ;; *) path="$parent/$link" ;; esac
  done
}

# 按清单顺序拼接模块，模块之间保留一个空行；标题模块之后插入生成提示。
render_platform() {
  local manifest="$1" module module_path body first=1
  while IFS= read -r module || [ -n "$module" ]; do
    module="${module%$'\r'}"
    module="${module#"${module%%[![:space:]]*}"}"
    module="${module%"${module##*[![:space:]]}"}"
    case "$module" in ''|'#'*) continue ;; esac
    if [ ! -f "$SRC_DIR/$module" ]; then
      echo "清单 $manifest 引用的模块不存在：src/$module" >&2
      return 1
    fi
    capture_path module_path resolve_module "$module" || return 1
    body="$(render_module "$module_path")" || return 1
    [ -n "$body" ] || continue
    if [ "$first" = 1 ]; then
      printf '%s\n' "$body" || return 1
      printf '\n<!-- 本文件由 build.sh 根据 src/ 生成，请修改 src/ 后重新运行 bash build.sh，不要直接编辑。 -->\n' || return 1
      first=0
    else
      printf '\n' || return 1
      printf '%s\n' "$body" || return 1
    fi
  done < "$manifest"
}


# mktemp 到登记路径之间暂缓退出，避免信号使 cleanup 看不到刚创建的对象。
pending_signal=""
trap 'pending_signal=130' INT
trap 'pending_signal=143' TERM
TMP_DIR="$(trap '' INT TERM; umask 077; exec mktemp -d "${TMPDIR:-/tmp}/agents-build.XXXXXX")"
trap 'cleanup 130' INT
trap 'cleanup 143' TERM
[ -z "$pending_signal" ] || exit "$pending_signal"

INITIAL_EXISTS=(); INITIAL_STATES=(); BACKUP_STATES=()
if [ "$CHECK_ONLY" = 0 ]; then
  for platform in ${PLATFORMS[@]+"${PLATFORMS[@]}"}; do
    name="$(printf '%s' "$platform" | tr '[:lower:]' '[:upper:]')"
    output="$SCRIPT_DIR/AGENTS-$name.md"
    [ ! -d "$output" ] || die "产物路径不能是目录：$output"
    initial_state="$(output_state "$output")" || die "无法读取构建前目标状态：$output"
    INITIAL_STATES+=("$initial_state")
    if [ "$initial_state" = missing ]; then INITIAL_EXISTS+=(0); else INITIAL_EXISTS+=(1); fi
  done
fi

for platform in ${PLATFORMS[@]+"${PLATFORMS[@]}"}; do
  [[ "$platform" =~ ^[a-z0-9_-]+$ ]] || { echo "非法平台名：$platform" >&2; STATUS=1; continue; }
  platform_path=""
  capture_path platform_path physical_dir "$PLATFORM_DIR/$platform" || { STATUS=1; continue; }
  manifest="$platform_path/manifest.txt"
  if [ ! -f "$manifest" ]; then
    echo "找不到平台清单：$manifest" >&2; STATUS=1; continue
  fi
  name="$(printf '%s' "$platform" | tr '[:lower:]' '[:upper:]')"
  output="$SCRIPT_DIR/AGENTS-$name.md"
  [ ! -d "$output" ] || { echo "产物路径不能是目录：$output" >&2; STATUS=1; continue; }
  if [ -e "$output" ] && [ ! -L "$output" ] && [ ! -f "$output" ]; then
    echo "产物路径不能是特殊文件：$output" >&2; STATUS=1; continue
  fi
  TMP_FILE="$TMP_DIR/$platform.md"
  if ! render_platform "$manifest" > "$TMP_FILE"; then STATUS=1; continue; fi
  if ! [ -s "$TMP_FILE" ] || ! head -n 1 "$TMP_FILE" | grep -q '^# '; then
    echo "产物必须非空且首行为一级标题：$platform" >&2; STATUS=1
  fi
  size="$(wc -c < "$TMP_FILE" | tr -d ' ')"
  # 十进制字符串比较，避免极大的用户上限触发 shell 整数溢出。
  if [ "${#size}" -gt "${#MAX_BYTES}" ] || { [ "${#size}" -eq "${#MAX_BYTES}" ] && [[ "$size" > "$MAX_BYTES" ]]; }; then
    echo "超出体积上限：AGENTS-$name.md 为 $size B，上限 $MAX_BYTES B" >&2; STATUS=1
  fi
  if [ "$CHECK_ONLY" = 1 ]; then
    rendered_state="$(output_state "$TMP_FILE")" || die "无法核验渲染结果"
    check_state="$(output_state "$output")" || check_state="invalid"
    if [[ "$check_state" = file:* ]] && [ "${check_state##*:}" = "${rendered_state##*:}" ]; then
      echo "一致：AGENTS-$name.md（$size B）"
    else
      echo "不一致：AGENTS-$name.md，请运行 bash build.sh" >&2; STATUS=1
    fi
  fi
done

# 任一平台失败时，不触碰任何正式产物。
[ "$STATUS" = 0 ] || exit "$STATUS"
if [ "$CHECK_ONLY" = 0 ]; then
  # 先准备全部同目录新文件与原产物备份；准备失败不触碰正式产物。
  initial_index=0
  for platform in ${PLATFORMS[@]+"${PLATFORMS[@]}"}; do
    name="$(printf '%s' "$platform" | tr '[:lower:]' '[:upper:]')"
    output="$SCRIPT_DIR/AGENTS-$name.md"
    TMP_FILE="$TMP_DIR/$platform.md"
    [ ! -d "$output" ] || { echo "产物路径不能是目录：$output" >&2; exit 1; }
    expected_existing="${INITIAL_EXISTS[$initial_index]}"
    expected_state="${INITIAL_STATES[$initial_index]}"
    initial_index=$((initial_index + 1))
    rendered_state="$(output_state "$TMP_FILE")" || die "无法核验渲染结果"
    if [ "$expected_existing" = 1 ]; then
      current_state="$(output_state "$output")" || die "无法核验准备前目标状态：$output"
      [ "$current_state" = "$expected_state" ] || die "准备前产物已并发修改，未改动：$output"
    fi
    if [[ "$expected_state" = file:* ]] && [ "${expected_state##*:}" = "${rendered_state##*:}" ]; then
      echo "无变化：AGENTS-$name.md"
      continue
    fi
    pending_signal=""
    trap 'pending_signal=130' INT
    trap 'pending_signal=143' TERM
    case "$expected_state" in
      file:*)
        fields="${expected_state#file:}"; fields="${fields#*:}"; fields="${fields#*:}"
        stage_mode="${fields%%:*}"
        ;;
      *) creation_mask="$(umask)"; stage_mode="$(printf '%03o' "$((0666 & ~creation_mask))")" ;;
    esac
    stage_record="$(trap '' INT TERM; umask 077; build_file_state prepare "$SCRIPT_DIR/.AGENTS-$name" "$TMP_FILE" "$stage_mode")" || die "无法安全准备暂存文件"
    stage="${stage_record%%$'\n'*}"; stage_fields="${stage_record#*$'\n'}"
    stage_state="${stage_fields%%$'\n'*}"; stage_fields="${stage_fields#*$'\n'}"
    stage_id="${stage_fields%%$'\n'*}"; stage_owner="${stage_fields#*$'\n'}"
    STAGED+=("$stage")
    STAGED_IDS+=("$stage_id")
    STAGED_OBJECT_IDS+=("$stage_owner")
    STAGED_STATES+=("$stage_state")
    OUTPUTS+=("$output")
    RENDERED+=("$TMP_FILE")
    BACKUPS+=(""); BACKUP_STATES+=(""); BACKUP_FILE_STATES+=(""); BACKUP_OBJECT_IDS+=("")
    trap 'cleanup 130' INT
    trap 'cleanup 143' TERM
    [ -z "$pending_signal" ] || exit "$pending_signal"
    [ "${stage_state##*:}" = "${rendered_state##*:}" ] || die "暂存与渲染摘要不一致：$stage"
    if [ "$expected_existing" = 1 ]; then
      before_backup="$(output_state "$output")" || die "无法核验备份前目标状态：$output"
      [ "$before_backup" = "$expected_state" ] || die "备份前产物已并发修改，未改动：$output"
      pending_signal=""
      trap 'pending_signal=130' INT
      trap 'pending_signal=143' TERM
      # 路径不含 CR/LF，以三行返回路径、状态与对象身份，空格/制表符均不会误拆。
      backup_record="$(trap '' INT TERM; umask 077; build_file_state backup "$output" "$SCRIPT_DIR/.AGENTS-backup" "$before_backup")" || die "无法安全备份产物：$output"
      backup="${backup_record%%$'\n'*}"
      backup_fields="${backup_record#*$'\n'}"
      backup_state="${backup_fields%%$'\n'*}"
      backup_owner="${backup_fields#*$'\n'}"
      BACKUPS[${#BACKUPS[@]} - 1]="$backup"
      BACKUP_STATES[${#BACKUP_STATES[@]} - 1]="$before_backup"
      BACKUP_FILE_STATES[${#BACKUP_FILE_STATES[@]} - 1]="$backup_state"
      BACKUP_OBJECT_IDS[${#BACKUP_OBJECT_IDS[@]} - 1]="$backup_owner"
      trap 'cleanup 130' INT
      trap 'cleanup 143' TERM
      [ -z "$pending_signal" ] || exit "$pending_signal"
    fi
  done
  PUBLISH_IN_PROGRESS=1
  for ((i = 0; i < ${#STAGED[@]}; i++)); do
    # 暂缓信号退出，只登记成功发布的项，不能回滚并发进程创建的失败目标。
    pending_signal=""
    replace_status=0
    trap 'pending_signal=130' INT
    trap 'pending_signal=143' TERM
    if [ -d "${OUTPUTS[$i]}" ]; then
      replace_status=1
    elif [ -z "${BACKUPS[$i]}" ]; then
      atomic_create_file "${STAGED[$i]}" "${OUTPUTS[$i]}" "${STAGED_STATES[$i]}" || replace_status=$?
    else
      build_file_state commit "${OUTPUTS[$i]}" "${STAGED[$i]}" "${BACKUP_STATES[$i]}" "${STAGED_STATES[$i]}" || replace_status=$?
    fi
    # rename 后源消失，或 link 后目标已有本次 inode，异常退出也必须登记回滚。
    published_matches=0
    if [ "$replace_status" != 0 ] && { [ -e "${STAGED[$i]}" ] || [ -L "${STAGED[$i]}" ]; }; then
      # 直接使用退出码，不在信号延迟区间运行命令替换，避免 Bash trap 解析重入。
      # 短助手继承忽略信号，必须完成 link 已发布但源名尚存在的归属登记。
      if (trap '' INT TERM; owned_file matches "${OUTPUTS[$i]}" "${STAGED_IDS[$i]}" 2>/dev/null); then
        published_matches=1
      fi
    fi
    if [ "$replace_status" = 0 ] || { [ ! -e "${STAGED[$i]}" ] && [ ! -L "${STAGED[$i]}" ]; } ||
        [ "$published_matches" = 1 ]; then
      published=$((i + 1))
    fi
    trap 'cleanup 130' INT
    trap 'cleanup 143' TERM
    if [ "$replace_status" != 0 ]; then
      echo "发布失败，正在回滚已替换的产物：${OUTPUTS[$i]}" >&2
    fi
    [ -z "$pending_signal" ] || exit "$pending_signal"
    [ "$replace_status" = 0 ] || exit "$replace_status"
  done
  PUBLISH_IN_PROGRESS=0
  for output in ${OUTPUTS[@]+"${OUTPUTS[@]}"}; do echo "已生成：${output##*/}"; done
fi
