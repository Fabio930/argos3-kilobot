#! /bin/bash
#
# Batch runner for every experiment variant (run it from the repository root):
#
#   VARIANT=<variant> ./src/examples/experiments/batch/loop_runs.sh src/examples/experiments/batch kilobot_ALF_BestN.argos
#   ./src/examples/experiments/batch/loop_runs.sh src/examples/experiments/batch kilobot_ALF_BestN.argos <variant>
#
# <variant>:  id_static     (ex quorum_analysis)            anon_static    (ex Parker_replica)
#             id_dynamic    (ex quorum_analysis_dynamic)    anon_dynamic   (ex Parker_replica_dynamic)
#             id_confined   (ex quorum_analysis_segregation) anon_confined (ex Parker_replica_segregation)
#
# Each variant has its own block of sweep values below. The runs of a setting are started in
# parallel (resources.sh sizes them on this machine), each in its own folder under .work/, and the
# raw logs are written to <O|P|Ps>results_loop_runs_<variant>[_<arena>A]/ with the prefix the
# analysis scripts expect. As soon as all the runs of a setting are there, it is processed in the
# background by analysis/<static|dynamic|segregation>/dump_results.py --leaf, merged into
# proc_data/<static|dynamic|segregation>/ and its raw logs are deleted. The settings already
# processed are listed in proc_data/processed_settings.txt and never run again, so an interrupted
# batch can be resumed. The analysis scripts read proc_data/<family>/ when run from the repository
# root (or from the external disk folder, once the data has been moved there).
#
# RUNS=<n> overrides the number of runs per configuration, HOP_COUNT=1 enables the hop check on
# ID-aware updates (default 0: its results and processed data go to folders of their own, with
# _hop-count in the name), SKIP_BUILD=1 skips the build check. See resources.sh for the parallel
# runs (MAX_JOBS, RUN_TIMEOUT, ...) and the external disk (ARCHIVE_DIR, MIN_FREE_GB).

if [ "$#" -lt 2 ]; then
    echo "Usage: loop_runs.sh (from the repository root) <base_config_dir> <base_config_file_name> [variant]"
    exit 1
fi

VARIANT=${3:-$VARIANT}
case "$VARIANT" in
    id_static|anon_static|id_dynamic|anon_dynamic|id_confined|anon_confined) ;;
    *)  echo "Error: set VARIANT to one of id_static anon_static id_dynamic anon_dynamic id_confined anon_confined" 1>&2
        exit 1;;
esac

wdir=`pwd`
base_config=$1$2
if [ ! -e $base_config ]; then
    base_config=$wdir/$1/$2
    if [ ! -e $base_config ]; then
        echo "Error: missing configuration file '$base_config'" 1>&2
        exit 1
    fi
fi

# Only one batch per folder: runs, logs and proc_data would otherwise mix
exec 9>"$wdir/.batch.lock"
if ! flock -n 9; then
    echo "Error: another batch is running in $wdir" 1>&2
    exit 1
fi

# never run a batch on stale binaries
if [[ "$SKIP_BUILD" != "1" ]]; then
    if ! make -C "$wdir/build" -j"$(nproc)" > /dev/null; then
        echo "Error: build failed, fix it before running the batch" 1>&2
        exit 1
    fi
fi

# Parallel runs sized on this machine (see resources.sh)
source "$(dirname "$0")/resources.sh"
PY="${PY:-python3}"
# Settings already processed into proc_data: <setting>\t<runs>
done_list="$wdir/proc_data/processed_settings.txt"
# Every run works in a folder of its own, so runs never share log or config files
work_root="$wdir/.work"
if ! mkdir -p "$work_root"; then
    echo "Error: cannot create '$work_root'" 1>&2
    exit 1
fi
# A failed processing of an earlier batch is tried again: its raw logs are still there
rm -f "$work_root/dump_failed"

# Without these the processing fails and the raw logs fill the disk
if ! "$PY" -c "import numpy, pandas" 2>/dev/null; then
    echo "Error: '$PY' cannot import numpy and pandas, needed by analysis/*/dump_results.py" 1>&2
    exit 1
fi

# The external disk for proc_data must be there before any run starts
check_archive_disk

# If proc_data was moved to the external disk during the batch (or an earlier one), the files
# written since then are merged there too, so all the results end up in one place
finalize_offload() {
    if [[ -n "$ARCHIVE_DIR" && -e "$wdir/proc_data/.offloaded" ]]; then
        if ! offload_proc_data; then
            echo "[$(date '+%F %T')] Final merge of proc_data into $ARCHIVE_DIR/proc_data failed: run the batch again to retry it" 1>&2
            return 1
        fi
        echo "[$(date '+%F %T')] All the processed data are in $ARCHIVE_DIR/proc_data: run the analysis scripts from $ARCHIVE_DIR"
    fi
}

# A robot log is complete when it has one line per tick and ends with a newline
# (a run writing while the disk fills up leaves non-empty but truncated logs)
log_complete() {
    local f=$1 lines=$2
    [[ -s "$f" && $(wc -l < "$f") -eq $lines && -z "$(tail -c 1 "$f" | tr -d '\n')" ]]
}

# One run in its own folder: logs moved to the setting folder only if all robots wrote them.
# Arguments: run number, setting folder, robots, lines of a complete log, then the sed expressions for the config.
run_job() {
    local i=$1 ctrl_par_dir=$2 robots=$3 log_lines=$4
    shift 4
    local kilo_file="run#${i}.tsv"
    local work="$work_root/$(echo "$ctrl_par_dir" | md5sum | cut -c1-16)_run${i}"
    rm -rf "$work"
    if ! mkdir -p "$work"; then
        echo "[$(date '+%F %T')] Run $i not started (cannot create $work) -- $ctrl_par_dir" 1>&2
        return 1
    fi
    # Absolute paths to the controller and loop functions: ARGoS runs inside the work folder
    sed "$@" -e "s|__SEED__|$i|g" -e "s|__KILOLOG__|$kilo_file|g" -e "s|\"build/|\"$wdir/build/|g" "$base_config" > "$work/exp.argos"
    # A run still going after RUN_TIMEOUT is stuck. timeout kills ARGoS and its robot processes
    # (same process group), and the run is tried again up to RUN_RETRIES times.
    local argos_status attempt start_s
    for (( attempt = 0; attempt <= RUN_RETRIES; attempt++ )); do
        start_s=$(date +%s)
        (cd "$work" && nice -n "$JOB_NICE" timeout --kill-after=30 "$RUN_TIMEOUT" argos3 -c exp.argos > argos.log 2>&1)
        argos_status=$?
        if [[ $argos_status -ne 124 && $argos_status -ne 137 ]]; then
            break
        fi
        echo "[$(date '+%F %T')] TIMEOUT run $i after $(( $(date +%s) - start_s )) s (attempt $(( attempt + 1 ))/$(( RUN_RETRIES + 1 ))) -- $ctrl_par_dir" 1>&2
        rm -f "$work"/quorum_log_agent#*.tsv
    done
    local missing=0
    for (( j = 0; j < robots; j++ )); do
        if ! log_complete "$work/quorum_log_agent#$j.tsv" "$log_lines"; then
            missing=1
            break
        fi
    done
    if [[ $argos_status -ne 0 || $missing == 1 ]]; then
        # Only complete runs go into the results
        echo "[$(date '+%F %T')] Run $i failed or incomplete (exit $argos_status) -- $ctrl_par_dir: logs discarded" 1>&2
    else
        echo "[$(date '+%F %T')] Done    run $i in $(( $(date +%s) - start_s )) s -- ${ctrl_par_dir#$res_dir/}"
        for (( j = 0; j < robots; j++ )); do
            mv "$work/quorum_log_agent#$j.tsv" "$ctrl_par_dir/quorum_log_agent#${j}_${kilo_file}"
        done
    fi
    rm -rf "$work"
}

# Results folder of the variant, with the prefix the extractors read the protocol from
# (O: ID-aware, P: anonymous, Ps: anonymous with k-sampling) and, for static and dynamic,
# the arena label at the end (smallA: 0.5 x 0.5 m, bigA: 1 x 1 m). family is the folder of the
# analysis scripts, and of the processed data in proc_data/.
case "$VARIANT" in
    id_static)     family=static;      res_prefix=O;  arena_tag=_smallA;;
    anon_static)   family=static;      res_prefix=P;  arena_tag=_bigA;;
    id_dynamic)    family=dynamic;     res_prefix=O;  arena_tag=_smallA;;
    anon_dynamic)  family=dynamic;     res_prefix=Ps; arena_tag=_bigA;;
    id_confined)   family=segregation; res_prefix=O;  arena_tag="";;
    anon_confined) family=segregation; res_prefix=P;  arena_tag="";;
esac
hop_tag=""
[[ "${HOP_COUNT:-0}" == "1" ]] && hop_tag=_hop-count
res_name="${res_prefix}results_loop_runs_${VARIANT}${hop_tag}${arena_tag}"
res_dir=$wdir/$res_name
family_dir=$wdir/proc_data/$family$hop_tag
mkdir -p "$res_dir"
if [[ -d "$wdir/results_loop_runs_$VARIANT" ]]; then
    echo "[$(date '+%F %T')] Warning: $wdir/results_loop_runs_$VARIANT (older layout) is not used: results now go to $res_dir" 1>&2
fi

# Only the folders of the settings with runs on disk are kept: a setting folder is created just
# before its runs start and removed, with the parent folders left empty, once its raw logs are gone.
remove_empty_dirs() {
    local dir=$1
    while [[ "$dir" != "$res_dir" && "$dir" == "$res_dir"/* ]] && rmdir "$dir" 2> /dev/null; do
        dir=$(dirname "$dir")
    done
}
# Empty folders left by an earlier batch (interrupted, or of settings that saved no logs)
find "$res_dir" -mindepth 1 -depth -type d -empty -delete

# Processes one setting whose runs are all there (run in the background): dump_results.py --leaf
# writes into a staging folder, then, one setting at a time, the staging folder is merged into
# proc_data/<family> and the setting added to the done list. Only then are its raw logs deleted.
# If anything fails, the raw logs stay and the batch stops before the next run (check_batch_health).
process_setting() {
    local ctrl_par_dir=$1 setting_key=$2
    local h
    h=$(echo "$ctrl_par_dir" | md5sum | cut -c1-16)
    local stage="$work_root/dump_$h" log="$work_root/dump_$h.log"
    rm -rf "$stage"
    if mkdir -p "$stage" \
        && (cd "$stage" && nice -n "$JOB_NICE" "$PY" "$wdir/analysis/$family/dump_results.py" --leaf "$ctrl_par_dir") > "$log" 2>&1 \
        && { flock 8 && "$PY" "$wdir/analysis/merge_proc_data.py" "$stage" "$family_dir" >> "$log" 2>&1 \
                     && printf '%s\t%s\n' "$setting_key" "$RUNS" >> "$done_list"; } 8> "$work_root/proc_data.lock"; then
        find "$ctrl_par_dir" -maxdepth 1 -name 'quorum_log_agent#*.tsv' -delete
        rm -rf "$stage" "$log"
        remove_empty_dirs "$ctrl_par_dir"
        echo "[$(date '+%F %T')] Processed into ${family_dir#$wdir/}: ${setting_key#$res_name/}"
    else
        echo "[$(date '+%F %T')] Processing failed for $setting_key: raw logs kept (see $log)" 1>&2
        echo "$setting_key" >> "$work_root/dump_failed"
    fi
}

########################################################
### parameters shared by the run function (P_*)      ###
### experiment length and variation times in seconds ###
########################################################
P_COMM="id"; P_DYN="false"; P_CONF="false"
P_REBROAD=0; P_HOPS=0; P_HOP_COUNT=${HOP_COUNT:-0}; P_EXP=0; P_COMMITTED=1; P_THR=0.8
P_QUEUE=1; P_K=0; P_VSTART=0; P_VEND=0; P_GT_AFTER=0; P_MIDDLE=0
P_INNER_X=1.0; P_INNER_Y=1.0; P_ROBOTS=25; P_TIME=900

calc() { LC_ALL=C awk "BEGIN { printf \"%.4f\", $1 }"; }

# committed robots on the left: the committed area is committed_percentage of the arena,
# so the density is the same in both areas. Returns the world x of the midline.
middle_x_area() {  # <inner_x> <committed_percentage>
    calc "$1 * ($2 - 0.5)"
}

# Runs the RUNS seeds of the current P_* configuration in parallel, with the raw logs in
# <target_dir>, then processes the setting in the background while the next one runs.
# <label> is not used any more (each run has its own folder): kept so the sweeps stay the same.
run_seeds() {
    local ctrl_par_dir=$1
    local setting_key="$res_name/${ctrl_par_dir#$res_dir/}"
    local log_lines=$(( ${P_TIME%.*} * 10 ))   # one log line per tick (10 ticks per second)
    # Processed into proc_data with all its runs: nothing left to do
    if grep -qxF "${setting_key}	${RUNS}" "$done_list" 2>/dev/null; then
        # Raw logs left by a batch stopped after the processing but before deleting them
        if [[ -d "$ctrl_par_dir" ]]; then
            echo "[$(date '+%F %T')] Already processed, raw logs left removed: ${setting_key#$res_name/}"
            find "$ctrl_par_dir" -maxdepth 1 -name 'quorum_log_agent#*.tsv' -delete
            remove_empty_dirs "$ctrl_par_dir"
        fi
        return
    fi
    if ! mkdir -p "$ctrl_par_dir"; then
        echo "Error: cannot create '$ctrl_par_dir'" 1>&2
        wait
        exit 1
    fi
    local wr=$(calc "$P_INNER_X + 0.10")
    local hr=$(calc "$P_INNER_Y + 0.10")
    local -a sed_args=(
        -e "s|__COMMUNICATION__|$P_COMM|g"
        -e "s|__DYNAMIC__|$P_DYN|g"
        -e "s|__CONFINED__|$P_CONF|g"
        -e "s|__BROADCAST_POLICY__|$P_REBROAD|g"
        -e "s|__MSG_HOPS__|$P_HOPS|g"
        -e "s|__HOP_COUNT__|$P_HOP_COUNT|g"
        -e "s|__MSG_EXPIRING_SECONDS__|$P_EXP|g"
        -e "s|__COMMITTED_PERC__|$P_COMMITTED|g"
        -e "s|__THRESHOLD__|$P_THR|g"
        -e "s|__QUORUM_BUFFER_DIM__|$P_QUEUE|g"
        -e "s|__K_SAMPLING__|$P_K|g"
        -e "s|__VARIATION_START_TIME__|$P_VSTART|g"
        -e "s|__VARIATION_END_TIME__|$P_VEND|g"
        -e "s|__GT_AFTER_VAR__|$P_GT_AFTER|g"
        -e "s|__MIDDLE_X_AREA__|$P_MIDDLE|g"
        -e "s|__ARENA_X__|$wr|g"
        -e "s|__ARENA_Y__|$hr|g"
        -e "s|__MID_X_TOP__|$(calc "$wr / 2")|g"
        -e "s|__MID_X_BOT__|$(calc "-$wr / 2")|g"
        -e "s|__MID_Y_TOP__|$(calc "$hr / 2")|g"
        -e "s|__MID_Y_BOT__|$(calc "-$hr / 2")|g"
        -e "s|__AGENT_DIST_X_MIN__|$(calc "-$P_INNER_X / 2")|g"
        -e "s|__AGENT_DIST_X_MAX__|$(calc "$P_INNER_X / 2")|g"
        -e "s|__AGENT_DIST_Y_MIN__|$(calc "-$P_INNER_Y / 2")|g"
        -e "s|__AGENT_DIST_Y_MAX__|$(calc "$P_INNER_Y / 2")|g"
        -e "s|__NUMROBOTS__|$P_ROBOTS|g"
        -e "s|__TIME_EXPERIMENT__|$P_TIME|g"
    )
    local i j run_done kilo_file n_logs
    local -a run_pids=()
    for i in $(seq 1 $RUNS); do
        kilo_file="run#${i}.tsv"
        # A run is done when the logs of all its robots are there
        run_done=1
        for (( j = 0; j < P_ROBOTS; j++ )); do
            if ! log_complete "$ctrl_par_dir/quorum_log_agent#${j}_${kilo_file}" "$log_lines"; then
                run_done=0
                break
            fi
        done
        if [[ $run_done == 1 ]]; then
            continue
        fi
        # Partial logs of this run (interrupted batch)
        rm -f "$ctrl_par_dir"/quorum_log_agent#*_"$kilo_file"
        wait_for_free_slot
        echo "[$(date '+%F %T')] Started run $i -- ${setting_key#$res_name/}"
        run_job "$i" "$ctrl_par_dir" "$P_ROBOTS" "$log_lines" "${sed_args[@]}" &
        run_pids+=($!)
    done
    (( ${#run_pids[@]} > 0 )) && wait "${run_pids[@]}"
    # All runs there: process the setting in the background while the next one runs.
    # The raw logs stay if processing fails.
    n_logs=$(find "$ctrl_par_dir" -maxdepth 1 -name 'quorum_log_agent#*.tsv' | wc -l)
    if (( n_logs == RUNS * P_ROBOTS )); then
        wait_for_free_slot
        process_setting "$ctrl_par_dir" "$setting_key" &
    else
        echo "Setting incomplete ($n_logs of $(( RUNS * P_ROBOTS )) logs), not processed: $setting_key" 1>&2
        # No run saved: no folder left for it
        remove_empty_dirs "$ctrl_par_dir"
    fi
}

dot2us() { echo "${1//./_}"; }

case "$VARIANT" in

########################################################################################
id_static)  # ex quorum_analysis
    experiment_length="900"; RUNS=${RUNS:-100}
    rebroadcast="1"; msg_expiring_sec="600"; numrobots="25"
    P_COMM="id"; P_COMMITTED=1; P_INNER_X=0.5; P_INNER_Y=0.5
    for P_TIME in $experiment_length; do
        for P_ROBOTS in $numrobots; do
            for P_REBROAD in $rebroadcast; do
                if [[ $P_REBROAD == "1" ]]; then messages_hops="0 1"; else messages_hops="0"; fi
                for P_EXP in $msg_expiring_sec; do
                    for P_HOPS in $messages_hops; do
                        dir=$res_dir/"ExperimentLength#$P_TIME/Rebroadcast#$P_REBROAD/Robots#$P_ROBOTS/MsgExpTime#$P_EXP/MsgHops#$P_HOPS"
                        run_seeds "$dir" "nrobots${P_ROBOTS}_rebroad${P_REBROAD}_hops${P_HOPS}_MsgExpTime${P_EXP}"
                    done
                done
            done
        done
    done;;

########################################################################################
anon_static)  # ex Parker_replica
    experiment_length="900"; RUNS=${RUNS:-100}
    rebroadcast="0"; numrobots="25 100"; msg_expiring_seconds="0 60 120 180 300 600"
    P_COMM="anonymous"; P_COMMITTED=1; P_INNER_X=1.0; P_INNER_Y=1.0; P_HOPS=0; P_K=0
    for P_TIME in $experiment_length; do
        for P_REBROAD in $rebroadcast; do
            for P_ROBOTS in $numrobots; do
                P_QUEUE=$((P_ROBOTS - 1))
                for P_EXP in $msg_expiring_seconds; do
                    dir=$res_dir/"ExperimentLength#$P_TIME/Rebroadcast#$P_REBROAD/Robots#$P_ROBOTS/MsgExpTime#$P_EXP/MsgHops#0"
                    run_seeds "$dir" "nrobots${P_ROBOTS}_rebroad${P_REBROAD}_MsgExpTime${P_EXP}"
                done
            done
        done
    done;;

########################################################################################
id_dynamic)  # ex quorum_analysis_dynamic
    experiment_length="1200"; RUNS=${RUNS:-100}
    P_VSTART=600; P_VEND=0
    rebroadcast="1 2"; msg_expiring_sec="60 120 180 300 600"; numrobots="25"
    threshold="0.8"; delta="0.68;0.92 0.92;0.68"
    P_COMM="id"; P_DYN="true"; P_INNER_X=0.5; P_INNER_Y=0.5
    for P_TIME in $experiment_length; do
        for P_ROBOTS in $numrobots; do
            for P_THR in $threshold; do
                for dlt_par in $delta; do
                    IFS=';' read -r P_COMMITTED P_GT_AFTER <<< "$dlt_par"
                    for P_REBROAD in $rebroadcast; do
                        if [[ $P_REBROAD == "1" ]]; then msg_hops="0 1"; else msg_hops="0"; fi
                        for P_HOPS in $msg_hops; do
                            for P_EXP in $msg_expiring_sec; do
                                dir=$res_dir/"ExperimentLength#$P_TIME/Threshold#$(dot2us $P_THR)/GT#$(dot2us $P_COMMITTED);$(dot2us $P_GT_AFTER)/Rebroadcast#$P_REBROAD/Robots#$P_ROBOTS/MsgExpTime#$P_EXP/MsgHops#$P_HOPS"
                                run_seeds "$dir" "nrobots${P_ROBOTS}_rebroad${P_REBROAD}_MsgHop${P_HOPS}_MsgExpTime${P_EXP}_Thr${P_THR}_Gt${P_COMMITTED}-${P_GT_AFTER}"
                            done
                        done
                    done
                done
            done
        done
    done;;

########################################################################################
anon_dynamic)  # ex Parker_replica_dynamic
    experiment_length="1200"; RUNS=${RUNS:-100}
    P_VSTART=600; P_VEND=0
    rebroadcast="0"; numrobots="25 100"; msg_expiring_seconds="60 180 600"
    threshold="0.8"; delta="0.68;0.92 0.92;0.68"
    P_COMM="anonymous"; P_DYN="true"; P_INNER_X=1.0; P_INNER_Y=1.0; P_HOPS=0
    for P_TIME in $experiment_length; do
        for P_THR in $threshold; do
            for dlt_par in $delta; do
                IFS=';' read -r P_COMMITTED P_GT_AFTER <<< "$dlt_par"
                for P_REBROAD in $rebroadcast; do
                    for P_ROBOTS in $numrobots; do
                        P_QUEUE=$((P_ROBOTS - 1))
                        if [ $P_ROBOTS -eq 25 ]; then k_sampling="1 4 9"; else k_sampling="1 19 39"; fi
                        for P_EXP in $msg_expiring_seconds; do
                            for P_K in $k_sampling; do
                                dir=$res_dir/"ExperimentLength#$P_TIME/Threshold#$(dot2us $P_THR)/GT#$(dot2us $P_COMMITTED);$(dot2us $P_GT_AFTER)/Rebroadcast#$P_REBROAD/Robots#$P_ROBOTS/MsgExpTime#$P_EXP/KSampling#$P_K/MsgHops#0"
                                run_seeds "$dir" "nrobots${P_ROBOTS}_rebroad${P_REBROAD}_MsgExpTime${P_EXP}_Thr${P_THR}_Gt${P_COMMITTED}-${P_GT_AFTER}_Ksamp${P_K}"
                            done
                        done
                    done
                done
            done
        done
    done;;

########################################################################################
id_confined)  # ex quorum_analysis_segregation
    experiment_length="900"; RUNS=${RUNS:-100}
    numrobots="25"; rebroadcast="2"; messages_hops="0"; msg_expiring_sec="60 120 180 300 600"
    threshold="0.80"; committed_percentage="0.68 0.76 0.84"
    arena_x_side=(0.500 1.000); arena_y_side=(0.500 0.250)
    P_COMM="id"; P_CONF="true"
    for P_TIME in $experiment_length; do
        for ap in "${!arena_x_side[@]}"; do
            P_INNER_X=${arena_x_side[$ap]}; P_INNER_Y=${arena_y_side[$ap]}
            for P_REBROAD in $rebroadcast; do
                for P_ROBOTS in $numrobots; do
                    for P_THR in $threshold; do
                        for P_COMMITTED in $committed_percentage; do
                            P_MIDDLE=$(middle_x_area $P_INNER_X $P_COMMITTED)
                            for P_HOPS in $messages_hops; do
                                for P_EXP in $msg_expiring_sec; do
                                    dir=$res_dir/"ExperimentLength#$P_TIME/ArenaType#$(dot2us $P_INNER_X);$(dot2us $P_INNER_Y)/Rebroadcast#$P_REBROAD/Robots#$P_ROBOTS/Threshold#$(dot2us $P_THR)/GT#$(dot2us $P_COMMITTED)/MsgHop#$P_HOPS/MsgExpTime#$P_EXP"
                                    run_seeds "$dir" "arenaX${P_INNER_X}_Y${P_INNER_Y}_nrobots${P_ROBOTS}_rebroad${P_REBROAD}_MsgExpTime${P_EXP}_Thr${P_THR}_GT${P_COMMITTED}"
                                done
                            done
                        done
                    done
                done
            done
        done
    done;;

########################################################################################
anon_confined)  # ex Parker_replica_segregation
    experiment_length="900"; RUNS=${RUNS:-100}
    rebroadcast="0"; numrobots="25 100"; k_sampling="0"
    threshold="0.80"; committed_percentage="0.68 0.76 0.84"
    msg_expiring_seconds="0"; messages_hops="0"
    arena_x_side=(1.000 2.000); arena_y_side=(1.000 0.500)
    P_COMM="anonymous"; P_CONF="true"
    for P_TIME in $experiment_length; do
        for ap in "${!arena_x_side[@]}"; do
            P_INNER_X=${arena_x_side[$ap]}; P_INNER_Y=${arena_y_side[$ap]}
            for P_ROBOTS in $numrobots; do
                P_QUEUE=$((P_ROBOTS - 1))
                for P_REBROAD in $rebroadcast; do
                    for P_THR in $threshold; do
                        for P_COMMITTED in $committed_percentage; do
                            P_MIDDLE=$(middle_x_area $P_INNER_X $P_COMMITTED)
                            for P_HOPS in $messages_hops; do
                                for P_EXP in $msg_expiring_seconds; do
                                    for P_K in $k_sampling; do
                                        dir=$res_dir/"ExperimentLength#$P_TIME/ArenaType#$(dot2us $P_INNER_X);$(dot2us $P_INNER_Y)/Rebroadcast#$P_REBROAD/Robots#$P_ROBOTS/Threshold#$(dot2us $P_THR)/GT#$(dot2us $P_COMMITTED)/MsgHop#$P_HOPS/MsgExpTime#$P_EXP/KSampling#$P_K"
                                        run_seeds "$dir" "arenaX${P_INNER_X}_Y${P_INNER_Y}_nrobots${P_ROBOTS}_rebroad${P_REBROAD}_MsgExpTime${P_EXP}_Thr${P_THR}_GT${P_COMMITTED}_Ksamp${P_K}"
                                    done
                                done
                            done
                        done
                    done
                done
            done
        done
    done;;
esac

# Wait for the runs and processing still in the background
wait
find "$res_dir" -mindepth 1 -depth -type d -empty -delete
final_status=0
finalize_offload || final_status=1
if [[ -e "$work_root/dump_failed" ]]; then
    echo "[$(date '+%F %T')] Simulations completed, but processing failed for:" 1>&2
    cat "$work_root/dump_failed" 1>&2
    exit 1
fi
data_dir=$family_dir
if [[ -n "$ARCHIVE_DIR" && -e "$wdir/proc_data/.offloaded" ]]; then
    data_dir="$ARCHIVE_DIR/proc_data/${family_dir#$wdir/proc_data/}"
fi
echo "[$(date '+%F %T')] All simulations completed. Processed data: $data_dir (python3 analysis/$family/plot_results.py --data $data_dir)"
exit $final_status
