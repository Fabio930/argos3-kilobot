# Compiling the code

Make sure you have ARGoS >= 3.0.0-beta52 installed!

Commands:
```shell
mkdir build
cd build
cmake -DCMAKE_BUILD_TYPE=Release ../src
make
sudo make install
```

## Lab 0
```shell
argos3 -c src/examples/experiments/kilobot_blinky.argos
```

## Lab 1.2
```shell
argos3 -c src/examples/experiments/kilobot_simple_movement.argos
```

## Lab 1.3
```shell
argos3 -c src/examples/experiments/kilobot_nonblocked_movement.argos
```

## Lab 2.1-2.2
```shell
argos3 -c src/examples/experiments/kilobot_speaker_listener.argos
```

## Lab 2.3-2.4
```shell
argos3 -c src/examples/experiments/kilobot_speaker_listener_mod.argos
```

## Lab 3
```shell
argos3 -c src/examples/experiments/kilobot_disperse.argos
```

## Lab 4
```shell
argos3 -c src/examples/experiments/kilobot_orbit.argos
```

## Lab 5
```shell
argos3 -c src/examples/experiments/kilobot_move_to_light.argos
```

## Lab 6
```shell
argos3 -c src/examples/experiments/kilobot_gradient_simple.argos
```

## Lab 7
```shell
argos3 -c src/examples/experiments/kilobot_sync.argos
```

# BestN quorum experiments

One branch (`quorum_analysis`) holds every variant of the experiment. The variant is chosen in the
`<hierarchicStruct>` node of the `.argos` file:

| variant          | `communication` | `dynamic` | `confined` | was branch                    |
|------------------|-----------------|-----------|------------|-------------------------------|
| `id_static`      | `id`            | `false`   | `false`    | `quorum_analysis`             |
| `anon_static`    | `anonymous`     | `false`   | `false`    | `Parker_replica`              |
| `id_dynamic`     | `id`            | `true`    | `false`    | `quorum_analysis_dynamic`     |
| `anon_dynamic`   | `anonymous`     | `true`    | `false`    | `Parker_replica_dynamic`      |
| `id_confined`    | `id`            | `false`   | `true`     | `quorum_analysis_segregation` |
| `anon_confined`  | `anonymous`     | `false`   | `true`     | `Parker_replica_segregation`  |

`dynamic` and `confined` cannot be used together. The robot-to-robot protocol (ID-aware / anonymous buffer,
rebroadcast policies, `hop_count`) lives in `src/examples/behaviors/quorum_comm.*` and
`quorum_structure.*`, which are identical in `QS_social_interaction_modulation`. The parameters of each variant are documented in
`src/examples/experiments/kilobot_ALF_BestN.argos`; the old branch tips are kept as `archive/<branch>` tags.

Single run with the GUI:
```shell
argos3 -c src/examples/experiments/kilobot_ALF_BestN.argos
```

Batch (from the repository root; rebuilds `build/` first):
```shell
./run_exp.sh batch id_dynamic
# same as
./src/examples/experiments/batch/loop_runs.sh src/examples/experiments/batch kilobot_ALF_BestN.argos id_dynamic
```

The runs of a setting are started in parallel, as many as this machine can hold
(`src/examples/experiments/batch/resources.sh`: CPUs, RAM, `MAX_JOBS`, `RUN_TIMEOUT`), each in its
own folder under `.work/`; a run whose logs are not complete is discarded and run again by the next
batch. The raw logs go to `<O|P|Ps>results_loop_runs_<variant>[_smallA|_bigA]/` (the prefix and the arena
label are those the analysis scripts read). As soon as all the runs of a setting are there, the setting
is processed in the background by `analysis/<family>/dump_results.py --leaf`, merged into
`proc_data/<family>/` (`static`, `dynamic` or `segregation`) and its raw logs are deleted. The settings
processed are listed in `proc_data/processed_settings.txt` and never run again, so a batch can be
stopped and started again. `HOP_COUNT=1` writes to folders of its own (`..._hop-count`, `proc_data/dynamic_hop-count/`).

External disk: before any run the batch looks for a disk mounted under `/media`, `/run/media` or `/mnt`
(the one that already has `argos3-kilobot_quorum_analysis_data/`, otherwise the one with the most free
space) and does not start if there is none (`ARCHIVE_DIR=<folder>` chooses it, `ARCHIVE_DIR=` runs
without it). Below `MIN_FREE_GB` free here (20 GB by default) `proc_data/` is merged into
`$ARCHIVE_DIR/proc_data/` (`analysis/merge_proc_data.py`), and at the end of the batch what is left goes
there too. The settings already on the external disk are skipped as well.

Analysis: `analysis/static`, `analysis/dynamic` and `analysis/segregation` contain the scripts of the
corresponding experiments. Run them from the repository root (or from `$ARCHIVE_DIR` once the data is
there): they read `proc_data/<family>/`. `--data <folder>` reads another folder, and run from a folder
that holds `proc_data/`, `msgs_data/`, ... directly they read that one, as before.
```shell
python3 analysis/dynamic/plot_results.py
python3 analysis/static/plot_results.py --data /media/<user>/<disk>/argos3-kilobot_quorum_analysis_data/proc_data/static
```
To process again by hand raw logs kept elsewhere, run `analysis/<family>/dump_results.py` from the folder
that holds the `*results_loop_runs_*` folders.

Minitests (build, buffer unit tests under AddressSanitizer, short runs of every variant):
```shell
./src/examples/experiments/minitest/run_minitests.sh
```

# Differences between Kilombo and ARGoS

## Kilombo
  * Architecture
    * Single-thread, single process wrapper around kilolib.h
      * Robots must run the same behavior
      * Global variables cannot be used to contain state
  * Models
    * Only model offered is the Kilobot
    * Motion is kinematics with simple overlap resolution
      * Robots cannot push other objects
    * Communication neglects obstructions
    * Message drop has uniform probability

## ARGoS
  * Architecture
    * Multi-thread, multi-process architecture
    * Robots can run different behaviors
    * Global variables can be used to contain state
  * Models
    * Models of Kilobot, other robots, boxes, cylinders
      * Motion is full 2D dynamics
      * Robots can push other objects
    * Communication considers obstruction
    * Message drop considers local density
