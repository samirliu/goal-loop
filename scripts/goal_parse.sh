#!/usr/bin/env bash
# goal_parse.sh - shared parsing layer of goal-loop. SOURCED, never executed.
# Every ledger/contract grammar rule lives exactly once so gate / ctl / audit
# cannot drift apart. Before v2.7 the same grammar was re-implemented in two
# or three scripts (two state_get, two objective parsers, two hash_std, three
# score validators) - each probe-campaign defect in this family was a bug in
# one copy that the other copy did not have.
#
# Conventions:
#   - project directory is the FIRST argument of every function
#   - pure functions: no globals read (callers keep their own $sd if they like)
#   - hostile-input contracts this layer must survive (the classes that
#     generated the probe campaigns): CRLF files, spaces in artifact paths,
#     negative numbers, backtick spans that look like contract tokens,
#     prose or empty expectations.
#   - unit tests: tests/test_parse.sh; end-to-end: tests/run_tests.sh

_gp_parse_dir=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
gp_r(){ tr -d '\r'; }

# The plan and --files use comma-separated project paths. Shell word
# splitting would both reject "Final Chapters.json" and accept two unrelated
# files named "Final" and "Chapters.json" in its place.
gp_file_list(){
  tr ',' '\n' | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e '/^$/d'
}

gp_ticked_files(){
  [ -f "$1/.goal/work-plan.md" ] || return 0
  sed -nE '/^- \[[xX]\]/s/.*[[:space:]|]files[=:]([^|]*).*/\1/p' "$1/.goal/work-plan.md" | gp_file_list
}

gp_file_landed(){
  local name=$2 match
  case "$name" in
    /*) [ -e "$name" ] && return 0 ;;
    *)  [ -e "$1/$name" ] && return 0 ;;
  esac
  # Expand explicit globs in the requested project. Keep spaces in every
  # match and do not count a dangling symlink as a landed file.
  case "$name" in
    *'*'*|*'?'*|*'['*)
      while IFS= read -r match; do
        case "$match" in
          /*) [ -e "$match" ] && return 0 ;;
          *)  [ -e "$1/$match" ] && return 0 ;;
        esac
      done < <(CDPATH='' cd -- "$1" && compgen -G "$name") ;;
  esac
  return 1
}

# ---- GNU awk resolution (macOS / BSD) --------------------------------------
# goal-loop needs GNU awk (3-arg match(re, arr) capture groups). macOS ships
# BSD awk as /usr/bin/awk and often has gawk off-PATH (Homebrew, ~/.local).
# Resolve once and keep the call sites saying `gawk`.
if ! command -v gawk >/dev/null 2>&1; then
  for _gp_gawk in "$HOME/.local/bin/gawk" /opt/homebrew/bin/gawk /usr/local/bin/gawk /usr/bin/gawk; do
    if [ -x "$_gp_gawk" ]; then
      _gp_gawk_bin="$_gp_gawk"
      gawk(){ "$_gp_gawk_bin" "$@"; }
      break
    fi
  done
  unset _gp_gawk
fi

gp_hash_std(){                                           # one stable content hash
  if command -v sha1sum >/dev/null 2>&1; then sha1sum | cut -c1-40
  else cksum | awk '{print $1}'; fi
}

# Content-bound worktree identity. The v2 prefix deliberately invalidates
# verdicts written against the former porcelain-only identity. Paths are
# NUL-delimited throughout, including names containing newlines or spaces.
gp_tree_hash_stream(){
  (
    set -o pipefail
    local output
    if command -v sha256sum >/dev/null 2>&1; then output=$(sha256sum | awk '{print $1}') || exit 4
    elif command -v shasum >/dev/null 2>&1; then output=$(shasum -a 256 | awk '{print $1}') || exit 4
    elif command -v openssl >/dev/null 2>&1; then output=$(openssl dgst -sha256 | awk '{print $NF}') || exit 4
    else echo 'GATE: ERROR sha256-unavailable' >&2; exit 4; fi
    case "$output" in ''|*[!0-9a-f]*) echo 'GATE: ERROR invalid-sha256-output' >&2; exit 4 ;; esac
    [ "${#output}" -eq 64 ] || { echo 'GATE: ERROR invalid-sha256-output' >&2; exit 4; }
    printf '%s\n' "$output"
  )
}

# Parse only watch fields outside backtick-quoted commands on AC lines.
# Values are emitted NUL-delimited; malformed declarations fail closed.
gp_watch_paths(){
  [ -f "$1/.goal/goal.md" ] || return 0
  gawk '
    /^## Acceptance criteria[[:space:]]*$/ { inside=1; next }
    inside && /^## / { inside=0 }
    inside && /^- AC-[0-9]+[ |]/ {
      line=$0; quoted=0
      for (i=1; i<=length(line); i++) {
        c=substr(line,i,1)
        if (c=="`") { quoted=!quoted; continue }
        if (!quoted && c=="|") {
          rest=substr(line,i)
          if (match(rest,/^\|[[:space:]]*watch[[:space:]]*:/)) {
            pos=i+RLENGTH; rest=substr(line,pos)
            sub(/^[[:space:]]*/,"",rest)
            if (substr(rest,1,1)!="`") { print "CTL: ERROR malformed-watch" > "/dev/stderr"; exit 4 }
            rest=substr(rest,2); end=index(rest,"`")
            if (end<2) { print "CTL: ERROR malformed-watch" > "/dev/stderr"; exit 4 }
            printf "%s%c", substr(rest,1,end-1), 0
            # Seek past the value without interpreting its contents as fields.
            while (i<=length(line) && substr(line,i,1)!="`") i++
            i++; while (i<=length(line) && substr(line,i,1)!="`") i++
          }
        }
      }
    }
  ' "$1/.goal/goal.md"
}

gp_tree_parent_ok(){
  local rest="$1" part prefix
  prefix=""
  while [ "${rest#*/}" != "$rest" ]; do
    part=${rest%%/*}; rest=${rest#*/}
    prefix="${prefix:+$prefix/}$part"
    [ ! -L "./$prefix" ] || return 4
  done
}

gp_watch_path_ok(){
  local path="$1" rest part prefix
  case "$path" in
    ''|/*|.|..|../*|*/..|*/../*|./*|*/.|*/./*|*//*|.goal|.goal/*|*/.goal|*/.goal/*|.git|.git/*|*/.git|*/.git/*) return 4 ;;
  esac
  rest="$path"; prefix=""
  while [ "${rest#*/}" != "$rest" ]; do
    part=${rest%%/*}; rest=${rest#*/}
    prefix="${prefix:+$prefix/}$part"
    [ ! -L "./$prefix" ] || return 4
    [ ! -e "./$prefix" ] || [ -d "./$prefix" ] || return 4
  done
}

gp_watch_validate(){
  (
    cd "$1" || exit 4
    local tmp path
    tmp=$(mktemp "${TMPDIR:-/tmp}/goal-watch.XXXXXX") || exit 4
    # Bash 3 may unwind function locals before the subshell EXIT trap. Freeze
    # the shell-quoted path now; never expand a vanished local during cleanup.
    # shellcheck disable=SC2064
    trap "$(printf 'rm -f -- %q' "$tmp")" EXIT
    gp_watch_paths . > "$tmp" || exit 4
    while IFS= read -r -d '' path; do
      gp_watch_path_ok "$path" || { echo 'CTL: ERROR unsafe-watch-path' >&2; exit 4; }
    done < "$tmp"
  )
}

gp_tree_digest(){
  (
    set -o pipefail
    cd "$1" || exit 4
    local tmp path file mode content prune p i missing_ok watched
    local -a args
    tmp=$(mktemp -d "${TMPDIR:-/tmp}/goal-tree.XXXXXX") || exit 4
    # shellcheck disable=SC2064
    trap "$(printf 'rm -rf -- %q' "$tmp")" EXIT
    # A command can exit successfully while returning empty or constant data.
    # Known-answer checks detect common dead/misconfigured hash instruments.
    content=$(printf '' | gp_tree_hash_stream) || exit 4
    [ "$content" = e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855 ] || { echo 'GATE: ERROR sha256-self-test-failed' >&2; exit 4; }
    content=$(printf 'abc' | gp_tree_hash_stream) || exit 4
    [ "$content" = ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad ] || { echo 'GATE: ERROR sha256-self-test-failed' >&2; exit 4; }
    if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
      # Git may return zero after skipping an unreadable directory. Its
      # warnings therefore invalidate discovery in both hashing backends.
      for mode in paths deleted index; do
        case "$mode" in
          paths) args=( --cached --others --exclude-standard ) ;;
          deleted) args=( --deleted ) ;;
          index) args=( --stage ) ;;
        esac
        if ! git ls-files "${args[@]}" -z > "$tmp/$mode" 2> "$tmp/git-error" || [ -s "$tmp/git-error" ]; then
          cat "$tmp/git-error" >&2
          echo 'GATE: ERROR incomplete-git-inventory' >&2
          exit 4
        fi
      done
    else
      : > "$tmp/deleted" || exit 4
      : > "$tmp/index" || exit 4
      prune=${GOAL_PRUNE:-}
      [ -n "$prune" ] || prune='node_modules venv .venv __pycache__ dist build target out vendor .mypy_cache .pytest_cache'
      [ ! -f .goalignore ] || prune="$prune $(grep -vE '^[[:space:]]*(#|$)' .goalignore | tr '\n' ' ')"
      args=(); i=0
      for p in $prune; do
        [ "$i" -eq 0 ] || args+=( -o )
        args+=( -name "$p" ); i=$((i+1))
      done
      find . \( -path './.goal' -o -path './.git' -o \( "${args[@]}" \) \) -prune -o \
        \( -type f -o -type l \) -print0 > "$tmp/paths" || exit 4
    fi
    gp_watch_paths . > "$tmp/watch" || exit 4
    : > "$tmp/watch-missing" || exit 4
    while IFS= read -r -d '' path; do
      gp_watch_path_ok "$path" || { echo 'GATE: ERROR unsafe-watch-path' >&2; exit 4; }
      if [ -d "./$path" ] && [ ! -L "./$path" ]; then
        find "./$path" \( -name .git -o -name .goal \) -prune -o \
          \( -type f -o -type l -o -type d \) -print0 >> "$tmp/paths" || exit 4
      else
        printf '%s\0' "$path" >> "$tmp/paths" || exit 4
        if [ ! -e "./$path" ] && [ ! -L "./$path" ]; then
          printf '%s\0' "$path" >> "$tmp/watch-missing" || exit 4
        fi
      fi
    done < "$tmp/watch"
    # Python also expands initialized Gitlinks, binding their HEAD and actual
    # worktree bytes. The shell fallback supports ordinary entries only; it
    # must refuse repositories rather than hash them as empty directories.
    # A runtime hashing error never falls back.
    if command -v python3 >/dev/null 2>&1 && [ -f "$_gp_parse_dir/goal_tree_digest.py" ] && \
       python3 -I -c 'import os,sys; sys.exit(0 if os.name == "posix" and hasattr(os,"O_NOFOLLOW") else 1)' 2>/dev/null; then
      # The Python record hasher already normalizes, deduplicates and sorts
      # paths. Avoid opening an append file once for every inventory entry.
      # Retain the checked external sort and all discovery/self-test failures.
      LC_ALL=C sort -zu "$tmp/paths" > "$tmp/sorted" || exit 4
      python3 -I "$_gp_parse_dir/goal_tree_digest.py" "$tmp/sorted" "$tmp/watch-missing" "$tmp/deleted" "$tmp/index"
      exit $?
    fi
    while IFS= read -r -d '' path; do printf '%s\0' "${path#./}" || exit 4; done < "$tmp/paths" > "$tmp/normalized" || exit 4
    LC_ALL=C sort -zu "$tmp/normalized" > "$tmp/sorted" || exit 4
    : > "$tmp/records" || exit 4
    while IFS= read -r -d '' path; do
      case "$path" in 160000\ *) echo 'GATE: ERROR gitlink-requires-python' >&2; exit 4 ;; esac
    done < "$tmp/index"
    while IFS= read -r -d '' path; do
      path=${path#./}
      case "$path" in .goal|.goal/*|.git|.git/*) continue ;; esac
      gp_tree_parent_ok "$path" || { echo 'GATE: ERROR symlink-parent' >&2; exit 4; }
      file="./$path" # leading '-' in a legal filename is never an option
      if [ -L "$file" ]; then
        mode=$(stat -c '%a' "$file" 2>/dev/null || stat -f '%Lp' "$file" 2>/dev/null) || exit 4
        content=$(readlink "$file" | gp_tree_hash_stream) || exit 4
        printf 'link\0%s\0%s\0%s\0' "$path" "$mode" "$content" >> "$tmp/records" || exit 4
      elif [ -f "$file" ]; then
        [ -r "$file" ] || exit 4
        mode=$(stat -c '%a' "$file" 2>/dev/null || stat -f '%Lp' "$file" 2>/dev/null) || exit 4
        content=$(gp_tree_hash_stream < "$file") || exit 4
        printf 'file\0%s\0%s\0%s\0' "$path" "$mode" "$content" >> "$tmp/records" || exit 4
      elif [ -d "$file" ]; then
        if [ -e "$file/.git" ] || [ -L "$file/.git" ]; then
          echo 'GATE: ERROR gitlink-requires-python' >&2; exit 4
        fi
        mode=$(stat -c '%a' "$file" 2>/dev/null || stat -f '%Lp' "$file" 2>/dev/null) || exit 4
        printf 'dir\0%s\0%s\0' "$path" "$mode" >> "$tmp/records" || exit 4
      elif [ ! -e "$file" ]; then
        # Only an explicitly watched missing path or a tracked deletion is a
        # legitimate tombstone. A listed untracked/discovered file vanishing
        # during hashing is an incomplete snapshot and must fail closed.
        missing_ok=0
        for p in "$tmp/watch-missing" "$tmp/deleted"; do
          while IFS= read -r -d '' watched; do
            if [ "${watched#./}" = "$path" ]; then missing_ok=1; break; fi
          done < "$p"
          [ "$missing_ok" -eq 0 ] || break
        done
        [ "$missing_ok" -eq 1 ] || { echo 'GATE: ERROR worktree-entry-vanished' >&2; exit 4; }
        printf 'deleted\0%s\0' "$path" >> "$tmp/records" || exit 4
      else
        echo "GATE: ERROR unsupported-worktree-entry" >&2; exit 4
      fi
    done < "$tmp/sorted"
    content=$(gp_tree_hash_stream < "$tmp/records") || exit 4
    printf 'v2-%s\n' "$content"
  )
}

gp_sha256_std(){                                         # one file -> 64 hex
  if command -v sha256sum >/dev/null 2>&1; then sha256sum < "$1" | cut -c1-64
  elif command -v openssl >/dev/null 2>&1; then openssl dgst -sha256 "$1" | awk '{print $NF}'
  else echo ""; fi
}

# BSD/GNU portability (v2.9): `sed -i` with no extension is GNU-only; on
# macOS/BSD sed swallows the expression as a backup suffix and corrupts or
# silently skips the edit. CI runs GNU only, so the bug hid until a macOS
# user. One in-place edit = transform to a sibling tmp + atomic mv.
gp_sed_inplace(){                                        # $1 expression $2 file
  local f="$2"
  sed "$1" "$f" > "$f.gptmp" || { rm -f "$f.gptmp"; return 1; }
  mv -f "$f.gptmp" "$f"
}

# ---- number validators ----------------------------------------------------
# A score is: optional '-', digits, optional single decimal part.
# "1.2.3", "1e3", "--5", "-.5" FAIL; "-10", "0", "7.5" pass.
gp_is_score(){ [[ $1 =~ ^-?[0-9]+(\.[0-9]+)?$ ]]; }
# Counters in state.rec are unsigned integers. Empty string FAILS.
gp_is_natural(){ [[ $1 =~ ^[0-9]+$ ]]; }

# ---- state.rec -------------------------------------------------------------
gp_state_get(){                                          # $1 project $2 key -> value or ""
  local f="$1/.goal/state.rec" line value=""
  [ -f "$f" ] || { echo ""; return; }
  # Read current bytes on every call. A gate asks for dozens of keys; four
  # processes per lookup used most of the finite settlement under contention.
  # Builtins preserve last-row wins, CR scrubbing and an unterminated last row
  # without caching a ledger snapshot across a check or controller mutation.
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in "$2="*) value=${line#*=}; value=${value//$'\r'/} ;; esac
  done < "$f"
  printf '%s\n' "$value"
}

# ---- goal.md contract grammar (references/gate.md section 1) --------------
# Missing goal.md is a legal pre-stamp state (STEP 1-contract). Readers must
# return empty silently - status must not spray "No such file" from parse.
gp_goal_r(){ [ -f "$1/.goal/goal.md" ] || return 0; gp_r < "$1/.goal/goal.md"; }
gp_contract_mode(){ grep -qE '^exit: *forge' < <(gp_goal_r "$1") && echo forge || echo threshold; }
gp_all_ac_ids(){ gp_goal_r "$1" | grep -oE '^- AC-[0-9]+' | sort -u | sed 's/^- //'; }
gp_ac_line_for(){
  local f="$1/.goal/goal.md" line prefix="- $2"
  [ -f "$f" ] || return 0
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line//$'\r'/}
    case "$line" in "$prefix "*|"$prefix|"*) printf '%s\n' "$line" ;; esac
  done < "$f"
}
# The same ERE grammar, evaluated in the current Bash instead of starting
# tr/awk/sed/tail for every field. Every call reads current contract bytes;
# no field cache survives a check or controller mutation.
gp_ac_field(){
  local line value="" matched=0 pattern="$3"
  while IFS= read -r line; do
    if [[ "$line" =~ $pattern ]]; then value=${BASH_REMATCH[1]}; matched=1; fi
  done < <(if [ "${4:-}" = calib ]; then gp_ac_calib_line "$1" "$2"; else gp_ac_line_for "$1" "$2"; fi)
  [ "$matched" -eq 0 ] || printf '%s\n' "$value"
  return 0
}
# Commands stay in backticks; AC lines are never split on '|' (commands
# contain pipes). The expectation is the line tail after "expected:".
gp_ac_check_cmd(){ gp_ac_field "$1" "$2" '^.*check: *`([^`]*)`.*$'; }
gp_ac_expected(){ gp_ac_field "$1" "$2" '^.*expected: *([^|]*)[[:space:]]*$'; }
gp_expected_hint(){
  printf '%s' 'In .goal/goal.md make expected: the last field of this single-line AC. Keep the full rubric in the criterion before check: and end a qualitative AC with expected: judged. No check ran for this criterion.'
}
gp_ac_baseline_marker(){ gp_ac_field "$1" "$2" '^.*baseline: *(delta|abs).*$'; }
gp_ac_probe_cmd(){ gp_ac_field "$1" "$2" '^.*probe: *`([^`]*)`.*$'; }
gp_ac_metric_re(){ gp_ac_field "$1" "$2" '^.*metric: *`([^`]*)`.*$'; }
gp_ac_tolerance(){ gp_ac_field "$1" "$2" '^.*tolerance: *([0-9.]+).*$'; }
# Calib fixtures belong to judged ACs. Backtick spans are command text, not
# calib declarations: strip them first, or an AC whose check greps the literal
# "calib:" is mistaken for a calibrated seat (v2.6 fix, kept here as law).
gp_ac_calib_line(){
  local line pattern='^([^`]*)`[^`]*`(.*)$'
  while IFS= read -r line; do
    while [[ "$line" =~ $pattern ]]; do line=${BASH_REMATCH[1]}${BASH_REMATCH[2]}; done
    printf '%s\n' "$line"
  done < <(gp_ac_line_for "$1" "$2")
}
gp_ac_calib_good(){ gp_ac_field "$1" "$2" '^.*calib:[^|]*good *= *([^ |]+).*$' calib; }
gp_ac_calib_bad(){ gp_ac_field "$1" "$2" '^.*calib:[^|]*bad *= *([^ |]+).*$' calib; }
gp_ac_calib_declared(){
  local value; value=$(gp_ac_field "$1" "$2" '^.*calib:[^|]*(good|bad) *=.*$' calib)
  [ -z "$value" ] && echo no || echo yes
}
# External/deferred check surface (v2.9): an `external:` command settles an AC
# against an OUT-OF-TREE source (CRM, prod metrics, an async peer review) that
# no in-tree file captures; `window:` = validity of the cached result in whole
# seconds - inside it, the recorded measurement in deferred.rec IS the check
# (re-querying a slow system every gate exit is not measurement, it is
# spinning). Backtick decoys stripped first: the calib law, kept.
# external: its command lives INSIDE backticks, so the calib line-strip would
# delete the very declaration it is looking for (v2.9 self-inflicted bug caught
# by t117). Greedy .* means the LAST external: span wins: a decoy inside the
# check: command sits earlier in the line than the real trailing declaration.
gp_ac_external_cmd(){ gp_ac_field "$1" "$2" '^.*external: *`([^`]*)`.*$'; }
gp_ac_window(){ gp_ac_field "$1" "$2" '^.*window: *([0-9]+).*$' calib; }
# Horizon layer (v2.9): a contract may declare `horizon-waived: <reason>` to
# accept an objective whose blind spot is unguarded. The parser only finds it;
# the refuse-at-stamp tooth lives in goal_ctl.sh.
gp_horizon_waived(){ gp_goal_r "$1" | grep -iE '^horizon-waived:[[:space:]]*[^[:space:]]' | tail -1 | sed -E 's/^[^:]*:[[:space:]]*//' | cut -c1-200; }
# var: (v2.9) a second capture-group regex pinning WHERE the measurement's
# dispersion comes from, so the significance band is computed from data
# instead of the AC author's memory of typical noise.
gp_ac_var_re(){ gp_ac_field "$1" "$2" '^.*var: *`([^`]*)`.*$'; }
# sd: (v2.9) stddev regex for significance bands on an objective metric -
# one capture group; extracts the measurement's spread (what benchmark
# harnesses actually print: "stddev: 1.4"), sqrt'd into the z-band.
gp_ac_sd_re(){ gp_ac_field "$1" "$2" '^.*sd: *`([^`]*)`.*$'; }
# ---- deferred.rec grammar (v2.9 external checks) ---------------------------
# Lives under .goal/evidence/ (digest-excluded, R6-fair) because the GATE
# writes it during a rerun batch - it is a measurement cache, not ledger state.
# 4 fields: id|verdict|tstamp|detail. Append-only; reader takes the LAST row
# per id (ties by file order - latest wins, the verdicts.rec law).
gp_defer_path(){ echo "$1/.goal/evidence/deferred.rec"; }
gp_defer_latest(){
  [ -f "$(gp_defer_path "$1")" ] || return 0
  gp_r < "$(gp_defer_path "$1")" | gawk -F'|' '{ id=$1; v=$2; t=$3+0; d=$4; sub(/\r$/,"",d); l=NR
    if (!(id in bt) || t > bt[id] || (t == bt[id] && l > bn[id])) {
      bt[id]=t; bn[id]=l; bv[id]=v; bd[id]=d } }
  END { for (id in bt) printf "%s|%s|%s|%s\n", id, bv[id], bt[id], bd[id] }'
}
gp_objective_ac(){  gp_goal_r "$1" | sed -nE 's/^objective: *(maximize|minimize) +(AC-[0-9]+).*/\2/p' | tail -1; }
gp_objective_dir(){ gp_goal_r "$1" | sed -nE 's/^objective: *(maximize|minimize) +(AC-[0-9]+).*/\1/p' | tail -1; }
# R3 frozen surface: AC section body + exit: + objective: lines. ctl stamp and
# gate check MUST hash the same thing or every legitimate run trips
# contract-tampered. This is that one definition.
gp_ac_body(){
  { gp_goal_r "$1" | awk '/^## Acceptance criteria[ ]*$/{f=1;next} f&&/^## /{f=0} f'
    gp_goal_r "$1" | grep -E '^(exit|objective|horizon-waived|quality):' || true
  }
}
gp_ac_body_hash(){ gp_ac_body "$1" | gp_hash_std | cut -c1-8; }

# Freeze the directly named local instruments through one shared path.
# Dependencies resolved by npm/imports still need explicit independent checks.
gp_script_freeze(){
  (
  set -o pipefail
  local scr f h
  {
    gp_goal_r "$1" | sed -nE 's/.*check: *`([^`]*)`.*/\1/p'
    gp_goal_r "$1" | sed -nE 's/.*probe: *`([^`]*)`.*/\1/p'
    gp_goal_r "$1" | sed -nE 's/.*external: *`([^`]*)`.*/\1/p'
  } | python3 -I -c '
from pathlib import Path
import re, shlex, sys
paths = set()
for line in sys.stdin:
    for token in shlex.split(line):
        if token.endswith((".sh", ".py", ".rb", ".js", ".mjs", ".cjs")):
            paths.add(token)
# Never freeze an unfinished output as an instrument. This includes missing
# outputs: creating the named file would also change the freeze. Read existing
# contracts with the original rules, independent of subsequent plan edits.
root = Path(sys.argv[1])
instruments = (root/".goal/checks").resolve()
stamp = sys.argv[2] == "--stamp"
if stamp:
    missing = []
    for path in sorted(paths):
        target = (root/path).resolve()
        if target.is_relative_to(instruments) and not target.is_file():
            missing.append(path)
    if missing:
        sys.exit("A named internal checker is missing at approval: " + ", ".join(missing)
                 + ". Write and calibrate it before stamping; creating it after approval would change the "
                 "frozen instrument set. Approval remains PENDING.")
plan = root/".goal/work-plan.md"
if paths and stamp and plan.is_file() and not plan.is_symlink():
    pending = re.findall(r"^- \[ \] T[0-9]+\b[^\n]*?\bfiles[=:] *([^|\n]+)", plan.read_text(), re.M)
    products = {(root/p.strip()).resolve() for row in pending for p in row.split(",") if p.strip()}
    for path in sorted(paths):
        target = (root/path).resolve()
        # Preparing an internal checker may itself be a work-plan task.
        if target in products and not target.is_relative_to(instruments):
            sys.exit("A pending deliverable would be frozen as a checker: " + path
                     + ". Approval remains PENDING. Keep original requirements and user-supplied commands. "
                     "For authored checks read the deliverable as data from a separate .goal/checks/ script "
                     "using the project root as working directory. Submit the corrected draft.")
for path in sorted(paths):
    sys.stdout.buffer.write(path.encode("utf-8")+b"\0")
' "$1" "${2:-}" | while IFS= read -r -d '' scr; do
    [ -n "$scr" ] || continue
    f="$1/$scr"
    [ "${scr#/}" != "$scr" ] && f="$scr"
    [ -f "$f" ] || continue
    h=$(gp_hash_std < "$f" | cut -c1-8) || exit 4
    printf '%s=%s;' "$scr" "$h"
  done
  )
}

# expected token -> a routing class the gate understands
gp_classify_expected(){
  local v=${1//[[:space:]]/}
  case "$v" in
    '') echo "exit0" ;;
    judged)    echo "judged" ;;
    maximize)  echo "maximize" ;;
    minimize)  echo "minimize" ;;
    exit=*)
      # An exit status is one byte. Keep prose and case reports out of
      # numeric comparisons and never reinterpret a malformed exit as judged.
      local status_pattern='^[[:space:]]*exit[[:space:]]*=[[:space:]]*0*([0-9]{1,3})[[:space:]]*$'
      if [[ "$1" =~ $status_pattern ]]; then
        local status=$((10#${BASH_REMATCH[1]}))
        if [ "$status" -eq 0 ]; then echo exit0; return; fi
        if [ "$status" -le 255 ]; then echo "rc $status"; return; fi
      fi
      echo invalid-exit ;;
    *)
      local op num pattern='^([<>=!]+)(-?([0-9]+(\.[0-9]*)?|\.[0-9]+))$'
      if [[ "$v" =~ $pattern ]]; then
        op=${BASH_REMATCH[1]}; num=${BASH_REMATCH[2]}
        case "$op" in
          '>='|'<='|'>'|'<'|'=='|'!=') echo "metric $op $num"; return ;;
        esac
      fi
      echo "judged" ;;                                 # prose (incl. v1.1) -> judged
  esac
}

# ---- measurement -----------------------------------------------------------
gp_strip_ansi(){                                         # colored CLIs must not cut the metric regex
  gawk '{ gsub(/\033\[[0-9;?]*[A-Za-z]/, "", $0); print }'
}
gp_extract_metric(){                                     # $1 text $2 regex-or-empty -> number or ""
  # regex via ENVIRON: -v would eat backslashes in the user's ERE. The pipeline
  # needs an EXPORT (assignment on the first command covers only printf).
  [ -n "$2" ] || return 0
  export MRE="$2"
  printf '%s\n' "$1" | gawk '{
    if (match($0, ENVIRON["MRE"], m)) {
      for (i = 1; i <= length(m); i++) if (m[i] != "") { print m[i]; exit }
    }
  }' | sed -nE 's/^[[:space:]]*(-?([0-9]+(\.[0-9]*)?|\.[0-9]+))[[:space:]]*$/\1/p' | head -1
  # Validate the entire capture. Truncating ".5", "1e3" or "1junk" changes
  # the measurement instead of reporting an unsupported/broken instrument.
}

# ---- verdict evidence extraction --------------------------------------------
# `artifact: <path> digest: <sha256>` in the evidence string. Greedy to the
# digest: token - artifact paths with spaces are legal file names; stopping at
# whitespace silently loses the path (probe-campaign D4).
gp_native_ev_field(){
  local ev="$1" field="$2"
  local binding='^native-review: [a-f0-9]{32} .* artifact: (.+) digest: ([a-f0-9]{64})$'
  # The host appends this pair after the independent reviewer's observation.
  if [[ "$ev" =~ $binding ]]; then printf '%s' "${BASH_REMATCH[$field]}"; fi
}
gp_ev_artifact(){
  local ev="${1#-|}" a=""
  case "$ev" in
    'native-review: '*) gp_native_ev_field "$ev" 1; return ;;
  esac
  a=$(printf '%s' "$ev" | sed -nE 's/^.*artifact:[[:space:]]*(.*[^[:space:]])[[:space:]]+digest:.*/\1/p' | head -1)
  [ -n "$a" ] || a=$(printf '%s' "$ev" | grep -oE 'artifact:[[:space:]]*[^[:space:]]+' | head -1 | sed -E 's/^artifact:[[:space:]]*//')
  printf '%s' "$a"
}
gp_ev_digest(){
  local ev="${1#-|}"
  case "$ev" in
    'native-review: '*) gp_native_ev_field "$ev" 2; return ;;
  esac
  printf '%s' "$ev" | grep -oE 'digest:[[:space:]]*(sha256:)?[a-f0-9]{8,64}' | head -1 | sed -E 's/^digest:[[:space:]]*(sha256:)?//'
}

# ---- verdicts.rec grammar ---------------------------------------------------
# 6 fields: id|verdict|iter|digest|command|evidence. Binding rows use derived
# ids (AC-N#good / AC-N#bad) - ordinary rows to the schema.
gp_verdict_ok(){ printf '%s' "$1" | awk -F'|' '{exit NF!=6}'; }
gp_verdict_verdict(){ printf '%s' "$1" | cut -d'|' -f2; }
# Latest row per id: max (iteration, then file order). An earlier version used
# `it >= best[id]` with unordered gawk iteration - two rows for one id in the
# same iteration left the winner to hash order, so a rebind result was
# effectively random. File order is ledger order: later binding wins.
gp_latest_verdicts(){
  [ -f "$1/.goal/verdicts.rec" ] || return 0
  gawk -F'|' '{
    id=$1; v=$2; it=$3+0; d=$4; e=$6; sub(/\r$/,"",e); l=NR
    if (!(id in best_it) || it > best_it[id] || (it == best_it[id] && l > best_l[id])) {
      best_it[id]=it; best_l[id]=l; ver[id]=v; dig[id]=d; ev[id]=e
    }
  } END{ for (id in best_it) printf "%s|%s|%s|%s|%s\n", id, ver[id], best_it[id], dig[id], ev[id] }' "$1/.goal/verdicts.rec"
}
# Contradiction scan: rows for one id bound to the SAME (iter, digest) that
# DISAGREE (distinct verdict values). Two concurrent verdicts on one bound
# state = the judge plane contradicts itself on unchanged tree state (R2 makes
# re-judging illegal while files are unchanged) - mechanically a conflict.
# Deliberately scoped to MAIN ids: calib derived rows (AC-N#good/#bad) may be
# re-graded within an iteration by design (100c), latest-wins resolves them.
gp_verdict_conflict(){                                 # $1 project $2 id $3 iter $4 digest -> yes|no
  local p="$1" id="$2" it="$3" d="$4"
  [ -f "$p/.goal/verdicts.rec" ] || { echo no; return; }
  gp_r < "$p/.goal/verdicts.rec" | gawk -F'|' -v id="$id" -v it="$it" -v d="$d" '
    { sub(/\r$/,"",$2)
      if ($1==id && $3+0==it+0 && $4==d) seen[$2]=1 }
    END { n=0; for (v in seen) n++; print (n>1) ? "yes" : "no" }'
}

# One judgment check for the Gate and the controller's upcoming iteration.
# Success prints the verdict, calibration flag, and reviewed file (for PASS).
# Failure prints the original Gate reason. No checks or reviewers are run here.
gp_judged_verdict()(
  reject(){ printf '%s\n' "$1"; exit 1; }
  local project="$1" id="$2" iter="$3" digest="$4" lv="$5" quality_ac="$6"
  local rec v vi vd ev art dig now cg cb g_rec b_rec gv gvi gvd bv bvi bvd
  local gve bve side fixture grade_evidence grade_artifact grade_digest calibrated=no
  # Judged AC: the stored seat verdict must be fresh (R7) and evidenced (R5).
  # Contradiction gate (v2.7): two seat rows bound to the SAME (iter,digest)
  # that disagree mean the judge plane contradicts itself on unchanged tree
  # state (R2 makes re-judging illegal here) - mechanically a conflict.
  [ "$(gp_verdict_conflict "$project" "$id" "$iter" "$digest")" = yes ] \
    && reject "verdict-conflict:$id (two verdicts bound to iter=$iter digest=$digest disagree - resolve the seats and rebind)"
  rec=$(printf '%s\n' "$lv" | gawk -F'|' -v want="$id" '$1==want{print}')
  v=$(printf '%s' "$rec" | cut -d'|' -f2)
  vi=$(printf '%s' "$rec" | cut -d'|' -f3)
  vd=$(printf '%s' "$rec" | cut -d'|' -f4)
  ev=$(printf '%s' "$rec" | cut -d'|' -f5-)
  [ -n "$v" ] || reject "not-covered:$id"
  if [[ "$digest" == v2-* && "$vd" =~ ^[0-9a-f]{1,12}$ ]]; then
    reject "digest-version-mismatch:$id (rebind judged evidence against current content)"
  fi
  [ "$vi" = "$iter" ] && [ "$vd" = "$digest" ] || reject "not-covered:$id (verdict bound to iter=$vi digest=$vd)"
  [ "$v" != FAIL ] || reject "open-FAIL:$id"
  [ "$id" != "$quality_ac" ] || [ "$v" = PASS ] || reject "quality-judgment-required:$id (visual quality cannot be waived as unverifiable)"
  if [ "$v" = PASS ]; then
    [ -n "$ev" ] || reject "evidence-missing:$id"
    # Mechanical binding (v2.5): the evidence must cite the exact artifact it
    # saw - `artifact: <path>` and `digest: <sha256-hex>`. The gate recomputes
    # and compares. A verdict that does not name what it examined, or names a
    # file whose bytes changed since, is worthless: verdict-unbound.
    # greedy match to the digest: token - artifact paths with spaces are
    # legal file names; stopping at whitespace silently loses the path.
    art=$(gp_ev_artifact "$ev"); dig=$(gp_ev_digest "$ev")
    [ -n "$art" ] && [ -n "$dig" ] || reject "verdict-unbound:$id (PASS evidence must cite artifact: <path> and digest: <sha256> - the seat must say WHAT it judged)"
    if [ -f "$project/$art" ]; then
      now=$(gp_sha256_std "$project/$art")
      case "$now" in "$dig"*) : ;; *) reject "verdict-unbound:$id (artifact $art changed since the verdict - digest mismatch)" ;; esac
    else
      reject "verdict-unbound:$id (artifact file $art not found)"
    fi
    # Calibration gate (v2.6, R9 applied to the judgment plane): if the AC
    # declared fixtures, the seat owed correct grades on both. A declared
    # fixture that never exists is a BROKEN instrument (fail-loud), never a
    # silent exemption - same fail-closed rule as metric probes.
    cg=$(gp_ac_calib_good "$project" "$id"); cb=$(gp_ac_calib_bad "$project" "$id")
    if [ -n "$cg" ] || [ -n "$cb" ]; then
      [ -n "$cg" ] && [ -n "$cb" ] || reject "calibration-malformed:$id (calib: needs BOTH good= and bad= fixtures)"
      [ -f "$project/$cg" ] || reject "calibration-broken:$id (good fixture $cg not found - instrument, not artifact)"
      [ -f "$project/$cb" ] || reject "calibration-broken:$id (bad fixture $cb not found - instrument, not artifact)"
      # fixtures are TREE state: their bytes must match the binding - reuse
      # the same verdict-unbound machinery per fixture via the ledger rule.
      g_rec=$(printf '%s\n' "$lv" | gawk -F'|' -v want="$id#good" '$1==want{print}')
      b_rec=$(printf '%s\n' "$lv" | gawk -F'|' -v want="$id#bad"  '$1==want{print}')
      gv=$(printf '%s' "$g_rec" | cut -d'|' -f2); gvi=$(printf '%s' "$g_rec" | cut -d'|' -f3); gvd=$(printf '%s' "$g_rec" | cut -d'|' -f4)
      bv=$(printf '%s' "$b_rec" | cut -d'|' -f2); bvi=$(printf '%s' "$b_rec" | cut -d'|' -f3); bvd=$(printf '%s' "$b_rec" | cut -d'|' -f4)
      # Each grade binds exactly its own fixture below. Substring citations
      # cannot establish identity and fail for overlapping fixture names.
      gve=$(printf '%s' "$g_rec" | cut -d'|' -f5-)
      bve=$(printf '%s' "$b_rec" | cut -d'|' -f5-)
      { [ "$gv" = PASS ] && [ "$gvi" = "$iter" ] && [ "$gvd" = "$digest" ]; } \
        || reject "calibration-missing:$id/good (needs a fresh PASS verdict for fixture $cg)"
      { [ "$bv" = FAIL ] && [ "$bvi" = "$iter" ] && [ "$bvd" = "$digest" ]; } \
        || reject "calibration-missing:$id/bad (known-bad fixture $cb needs a fresh FAIL verdict)"
      for side in good bad; do
        [ "$(gp_verdict_conflict "$project" "$id#$side" "$iter" "$digest")" != yes ] \
          || reject "verdict-conflict:$id#$side (calibration grades disagree on unchanged evidence)"
        fixture="$cg"; grade_evidence="$gve"
        [ "$side" = good ] || { fixture="$cb"; grade_evidence="$bve"; }
        grade_artifact=$(gp_ev_artifact "$grade_evidence"); grade_digest=$(gp_ev_digest "$grade_evidence")
        [ "$grade_artifact" = "$fixture" ] && [ "${#grade_digest}" -eq 64 ] \
          || reject "calibration-unbound:$id/$side (grade must bind the actual fixture path and full SHA-256)"
        [ "$(gp_sha256_std "$project/$fixture")" = "$grade_digest" ] \
          || reject "calibration-unbound:$id/$side (fixture digest mismatch)"
      done
      calibrated=yes
    fi
    printf 'PASS\n%s\n%s\n' "$calibrated" "$art"
  elif [ "$v" = UNVERIFIABLE ]; then
    case "$ev" in
      *PROBE=*REASON=*) printf 'UNVERIFIABLE\n' ;;
      *) reject "evidence-missing:$id (PROBE/REASON required)" ;;
    esac
  else
    reject "bad-verdict:$id=$v"
  fi
)

# The controller checks the upcoming iteration without rerunning checks.
gp_review_status(){
  local project="$1" iteration="$2" digest="$3" quality_ac="$4"
  local id verdict status latest
  latest=$(gp_latest_verdicts "$project")
  for id in $(gp_all_ac_ids "$project"); do
    [ "$(gp_classify_expected "$(gp_ac_expected "$project" "$id")")" = judged ] || continue
    if verdict=$(gp_judged_verdict "$project" "$id" "$iteration" "$digest" "$latest" "$quality_ac"); then
      status=${verdict%%$'\n'*}
      verdict=
    else
      status=REJECTED
    fi
    printf '%s\t%s\t%s\t%s\t%s\n' "$id" "$status" \
      "$(gp_ac_calib_good "$project" "$id")" "$(gp_ac_calib_bad "$project" "$id")" "$verdict"
  done
}

# ---- task= id grammar (R12/A1: ledger law, enforced by the writer) ----------
# Optional trailing tag is either a fallback: token or a recovery token.
# Recovery vocabulary is CLOSED (parallel-wave runtime robustness).
gp_task_ok(){ grep -qE \
  '^T[0-9]+\[crew:[0-9]+\]( *\((fallback:[a-z0-9-]+|stall-recovered|tool-error-fixed|re-run:(stall|tool-error|death))\))?$' <<< "$1"; }
gp_task_fallback(){ printf '%s' "$1" | sed -nE 's/.*\(fallback:([a-z0-9-]+)\).*/\1/p'; }
gp_task_recovery(){ printf '%s' "$1" | sed -nE 's/.*\((stall-recovered|tool-error-fixed|re-run:(stall|tool-error|death))\).*/\1/p'; }

# ---- worker-fault vocabulary (parallel-wave runtime robustness) ------------
# A worker in a parallel wave can die, stall, hit a broken tool/env, or be
# killed by the provider. The controller sees the failure; the ledger must
# carry it. The class x outcome pair is CLOSED and maps to exactly one task=
# suffix, so the suffix can never be self-declared: ctl derives it from the
# declared fault and audit A11 checks both directions.
gp_fault_suffix(){                                   # $1 class $2 outcome -> suffix | ""
  case "$1/$2" in
    stall/resume)              echo "stall-recovered" ;;
    tool-error/resume)         echo "tool-error-fixed" ;;
    stall/re-run)              echo "re-run:stall" ;;
    tool-error/re-run)         echo "re-run:tool-error" ;;
    death/re-run)              echo "re-run:death" ;;
    provider-fatal/take-over)  echo "fallback:provider-fatal" ;;
    *) echo "" ;;
  esac
}
gp_fault_class_ok(){ case " $1 " in *" $2 "*) return 0 ;; *) return 1 ;; esac; }
gp_fault_classes(){ echo "stall tool-error death provider-fatal"; }
gp_fault_outcomes(){ echo "resume re-run take-over"; }

