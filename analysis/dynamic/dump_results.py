import data_extractor as dex
import os
import sys
import logging
from multiprocessing import Pool

# Setup logging
def setup_logging():
    logging.basicConfig(
        level=logging.DEBUG,
        format='%(asctime)s %(message)s',
        handlers=[logging.StreamHandler(sys.stdout)]
    )

# Check command line inputs
def check_inputs():
    ticks = 10
    if len(sys.argv) > 3:
        logging.error("Too many arguments --EXIT--")
        exit()
    if len(sys.argv) > 1:
        for i in range(len(sys.argv)):
            if sys.argv[i] == '-t':
                if i + 1 >= len(sys.argv):
                    logging.error("BAD format input --EXIT--")
                    exit()
                try:
                    ticks = int(sys.argv[i + 1])
                except:
                    logging.error("BAD format input\n-t must be followed by a positive integer --EXIT--")
                    exit()
    if ticks <= 0:
        logging.error("BAD format -t input type\nmust input a positive integer greater than zero --EXIT--")
        exit()
    return ticks

def extract_task(task):
    base, agents_path, exp_length, communication, n_agents, threshold, delta_str, ticks_per_sec, msg_exp_time, msg_hops, k_sampling, sub_path = task
    results = dex.Results()
    results.ticks_per_sec = ticks_per_sec
    try:
        results.extract_k_data(base, agents_path, exp_length, communication, n_agents, threshold, delta_str, msg_exp_time, msg_hops, k_sampling, sub_path)
    finally:
        del results

# Process folder with retries and memory management
def process_folder(task):
    sub_path = task[11]
    try:
        extract_task(task)
    except KeyError as e:
        logging.error(f"MemoryError processing {sub_path}: {e}")
    except Exception as e:
        logging.error(f"Error processing {sub_path}: {e}")
        logging.debug(f"Exception details: {e}", exc_info=True)
    return sub_path

def leaf_tasks(leaf, ticks_per_sec):
    """Task of one setting folder: the same the folder walk in main builds for it."""
    base, rel, lv = leaf_base_and_levels(leaf)
    exp_length = int(lv["ExperimentLength"])
    threshold = float(lv["Threshold"].replace('_', '.'))
    delta_str = lv["GT"].replace('_', '.')
    communication = int(lv["Rebroadcast"])
    n_agents = int(lv["Robots"])
    msg_exp_time = int(lv["MsgExpTime"])
    # KSampling# is optional: without it k_sampling = 0
    k_sampling = int(lv.get("KSampling", 0))
    msg_hops = lv["MsgHops"]
    agents_path = os.path.join(base, *rel[:5])
    return [(base, agents_path, exp_length, communication, n_agents, threshold, delta_str, ticks_per_sec, msg_exp_time, msg_hops, k_sampling, leaf)]

# --leaf <setting folder>: process only that folder, in this process (loop_runs.sh calls it as
# soon as all the runs of a setting are there). The output goes to the current folder, as for the
# folder walk. Exit status 1 if the processing fails, so the raw logs are not deleted.
def pop_leaf_arg():
    if "--leaf" not in sys.argv:
        return None
    i = sys.argv.index("--leaf")
    if i + 1 >= len(sys.argv):
        logging.error("--leaf needs a setting folder --EXIT--")
        sys.exit(2)
    leaf = sys.argv[i + 1]
    del sys.argv[i:i + 2]
    return os.path.abspath(leaf)

def leaf_base_and_levels(leaf):
    """Results folder holding the setting folder, and the <name>#<value> levels below it."""
    parts = leaf.rstrip("/").split("/")
    for i in range(len(parts) - 1, -1, -1):
        if parts[i].lower().startswith(("oresults", "presults", "psresults")):
            levels = {}
            for p in parts[i + 1:]:
                if "#" in p:
                    name, value = p.split("#", 1)
                    levels[name] = value
            return "/".join(parts[:i + 1]), parts[i + 1:], levels
    raise ValueError(f"{leaf} is not inside an Oresults_/Presults_/Psresults_ folder")

def count_runs(leaf, n_agents):
    return len([f for f in os.listdir(leaf) if f.endswith(".tsv")]) // max(1, n_agents)

def process_leaf(leaf, ticks_per_sec):
    try:
        tasks = leaf_tasks(leaf, ticks_per_sec)
        for task in tasks:
            extract_task(task)
    except (Exception, SystemExit) as e:
        # SystemExit too: the extractor exits on a log longer than the experiment
        logging.error(f"Processing failed for {leaf}: {e!r}")
        logging.debug("Exception details", exc_info=True)
        return 1
    logging.info(f"Processed {leaf} ({len(tasks)} task{'s' if len(tasks) > 1 else ''})")
    return 0

def main():
    setup_logging()
    leaf = pop_leaf_arg()
    ticks_per_sec = check_inputs()
    if leaf is not None:
        sys.exit(process_leaf(leaf, ticks_per_sec))
    # Only the folder walk needs psutil
    import psutil

    tasks = []

    for base in dex.Results().bases:
        for exp_l_dir in sorted(os.listdir(base)):
            if '.' not in exp_l_dir and '#' in exp_l_dir:
                exp_l_path = os.path.join(base, exp_l_dir)
                exp_length = int(exp_l_dir.split('#')[1])
                for thr_dir in sorted(os.listdir(exp_l_path)):
                    if '.' not in thr_dir and '#' in thr_dir:
                        thr_path = os.path.join(exp_l_path, thr_dir)
                        threshold = float(thr_dir.split('#')[1].replace('_', '.'))
                        for Dgt_dir in sorted(os.listdir(thr_path)):
                            if '.' not in Dgt_dir and '#' in Dgt_dir:
                                Dgt_path = os.path.join(thr_path, Dgt_dir)
                                delta_str = Dgt_dir.split('#')[1].replace('_', '.')
                                for comm_dir in sorted(os.listdir(Dgt_path)):
                                    if '.' not in comm_dir and '#' in comm_dir:
                                        comm_path = os.path.join(Dgt_path, comm_dir)
                                        communication = int(comm_dir.split('#')[1])
                                        for agents_dir in sorted(os.listdir(comm_path)):
                                            if '.' not in agents_dir and '#' in agents_dir:
                                                n_agents = int(agents_dir.split('#')[1])
                                                agents_path = os.path.join(comm_path, agents_dir)
                                                for pre_folder in sorted(os.listdir(agents_path)):
                                                    if '.' not in pre_folder:
                                                        msg_exp_time = int(pre_folder.split('#')[-1])
                                                        sub_path = os.path.join(agents_path, pre_folder)
                                                        # il livello KSampling# e' opzionale: se manca, sotto MsgExpTime# ci sono direttamente le MsgHops# (k_sampling = 0)
                                                        k_entries = []
                                                        for k_folder in sorted(os.listdir(sub_path)):
                                                            if '.' in k_folder: continue
                                                            if k_folder.startswith("KSampling#"):
                                                                k_entries.append((int(k_folder.split('#')[-1]), os.path.join(sub_path, k_folder)))
                                                            elif k_folder.startswith("MsgHops#") and (0, sub_path) not in k_entries:
                                                                k_entries.append((0, sub_path))
                                                        for k_sampling, k_path in k_entries:
                                                                for hops_folder in sorted(os.listdir(k_path)):
                                                                    if '.' not in hops_folder and hops_folder.startswith("MsgHops#"):
                                                                        msg_hops = hops_folder.split('#')[-1]
                                                                        path = os.path.join(k_path, hops_folder)
                                                                        tasks.append((base, agents_path, exp_length, communication, n_agents, threshold, delta_str, ticks_per_sec, msg_exp_time, msg_hops, k_sampling, path))

    if not tasks:
        logging.info("No tasks found")
        return

    # Pool di processi: ogni worker elabora una cartella alla volta, senza attese tra un avvio e l'altro.
    # Il numero di worker e' limitato dalle CPU e dalla memoria disponibile (stima per il task piu' grande).
    max_agents = max(t[4] for t in tasks)
    est_task_mb = max(256, 100 * max_agents * 1200 * 6 / (1024 * 1024) * 3)
    available_mb = psutil.virtual_memory().available / (1024 * 1024)
    n_workers = max(1, min(os.cpu_count() or 1, int((available_mb - 2048) // est_task_mb), len(tasks)))
    # i task piu' pesanti (piu' agenti) partono per primi per bilanciare il carico
    tasks.sort(key=lambda t: -t[4])
    logging.info(f"Starting {len(tasks)} tasks on {n_workers} workers")

    with Pool(processes=n_workers, maxtasksperchild=20) as pool:
        for done, path in enumerate(pool.imap_unordered(process_folder, tasks), start=1):
            logging.info(f"[{done}/{len(tasks)}] completed {path}")

    logging.info("All tasks completed.")

if __name__ == "__main__":
    main()