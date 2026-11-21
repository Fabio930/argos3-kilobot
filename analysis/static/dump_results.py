import os, sys, logging
import data_extractor as dex
from multiprocessing import Pool

# Setup logging
def setup_logging():
    logging.basicConfig(
        level=logging.DEBUG,
        format='%(asctime)s %(message)s',
        handlers=[logging.StreamHandler(sys.stdout)]
    )

# Check command line inputs
# -t <ticks>  : ticks per second (default 10)
def check_inputs():
    ticks = 10
    args = sys.argv[1:]
    if len(args) > 2:
        logging.error("Too many arguments --EXIT--")
        exit()
    i = 0
    while i < len(args):
        if args[i] == '-t':
            if i + 1 >= len(args):
                logging.error("BAD format input --EXIT--")
                exit()
            try:
                ticks = int(args[i + 1])
            except:
                logging.error("BAD format input\n-t must be followed by a positive integer --EXIT--")
                exit()
            i += 2
        else:
            logging.error("BAD format input\nusage: [-t <positive integer>] --EXIT--")
            exit()
    if ticks <= 0:
        logging.error("BAD format -t input type\nmust input a positive integer greater than zero --EXIT--")
        exit()
    return ticks

# Number of valid messages hidden from the buffers for P.1.1
def p11_buf_cuts(n_agents):
    return sorted({1, n_agents // 5, 2 * n_agents // 5})

def extract_task(task):
    base, dtemp, exp_length, n_agents, communication, msg_exp_time,msg_hops, buf_cut, sub_path,ticks_per_sec,states = task
    results = dex.Results()
    results.ticks_per_sec = ticks_per_sec
    try:
        results.extract_k_data(base, dtemp, exp_length, communication, n_agents, msg_exp_time, msg_hops, sub_path, states, buf_cut)
    finally:
        del results

# Process folder with retries and memory management
def process_folder(task):
    sub_path, buf_cut = task[8], task[7]
    try:
        extract_task(task)
    except KeyError as e:
        logging.error(f"KeyError processing {sub_path}: {e}")
    except Exception as e:
        logging.error(f"Error processing {sub_path}: {e}")
        logging.debug(f"Exception details: {e}", exc_info=True)
    return sub_path, buf_cut

def leaf_tasks(leaf, ticks_per_sec):
    """Tasks of one setting folder: the same the folder walk in main builds for it."""
    base, rel, lv = leaf_base_and_levels(leaf)
    exp_length = int(lv["ExperimentLength"])
    communication = int(lv["Rebroadcast"])
    n_agents = int(lv["Robots"])
    msg_exp_time = int(lv["MsgExpTime"])
    msg_hops = int(lv["MsgHops"])
    dtemp = os.path.join(base, *rel[:3])
    is_p = os.path.basename(base).lower().startswith("presults")
    buf_cuts = [0] + (p11_buf_cuts(n_agents) if is_p and msg_exp_time > 0 else [])
    # Committed agents drawn for every run of this setting (the walk draws them for 100 runs)
    states = dex.Results().assign_states(n_agents, count_runs(leaf, n_agents))
    return [(base, dtemp, exp_length, n_agents, communication, msg_exp_time, msg_hops, buf_cut, leaf, ticks_per_sec, states)
            for buf_cut in buf_cuts]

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

    states_by_gt = {25:dex.Results().assign_states(25,100),100:dex.Results().assign_states(100,100)}
    for base in dex.Results().bases:
        is_p = os.path.basename(base).lower().startswith("presults")
        for adir in sorted(os.listdir(base)):
            if '.' not in adir and '#' in adir:
                pre_apath = os.path.join(base, adir)
                exp_length = int(adir.split('#')[1])
                for dir in sorted(os.listdir(pre_apath)):
                    if '.' not in dir and '#' in dir:
                        communication = int(dir.split('#')[1])
                        pre_path = os.path.join(pre_apath, dir)
                        for zdir in sorted(os.listdir(pre_path)):
                            if '.' not in zdir and '#' in zdir:
                                n_agents = int(zdir.split('#')[1])
                                dtemp = os.path.join(pre_path, zdir)
                                for pre_folder in sorted(os.listdir(dtemp)):
                                    if '.' not in pre_folder:
                                        msg_exp_time = int(pre_folder.split('#')[-1])
                                        # P.0 (T_m = 0) e P.1.0 con buffer pieno; per T_m > 0 anche P.1.1 con X in [1, n/5, 2n/5]
                                        buf_cuts = [0] + (p11_buf_cuts(n_agents) if is_p and msg_exp_time > 0 else [])
                                        sub_path = os.path.join(dtemp,pre_folder)
                                        for folder in sorted(os.listdir(sub_path)):
                                            if '.' not in folder:
                                                msg_hops = int(folder.split('#')[-1])
                                                path = os.path.join(sub_path,folder)
                                                for buf_cut in buf_cuts:
                                                    tasks.append((base, dtemp, exp_length, n_agents, communication, msg_exp_time,msg_hops,buf_cut,path,ticks_per_sec,states_by_gt.get(n_agents)))

    if not tasks:
        logging.info("No tasks found")
        return
    logging.info(f"Starting {len(tasks)} tasks")

    # Memoria di picco stimata per task (misurata: ~2.4 GB con 100 agenti x 100 run), scala con agenti^2.
    def task_mb(n_agents):
        return max(512, 2600 * (n_agents / 100) ** 2)

    # I task si raggruppano per numero di agenti: ogni gruppo usa tanti worker quanti ne stanno in memoria.
    # I gruppi piu' pesanti partono per primi.
    done = 0
    for n_agents in sorted({t[3] for t in tasks}, reverse=True):
        group = [t for t in tasks if t[3] == n_agents]
        available_mb = psutil.virtual_memory().available / (1024 * 1024)
        n_workers = max(1, min(os.cpu_count() or 1, int((available_mb - 2048) // task_mb(n_agents)), len(group)))
        logging.info(f"{len(group)} tasks with {n_agents} agents on {n_workers} workers")
        with Pool(processes=n_workers, maxtasksperchild=1) as pool:
            for sub_path, buf_cut in pool.imap_unordered(process_folder, group):
                done += 1
                logging.info(f"[{done}/{len(tasks)}] completed {sub_path}" + (f" (X={buf_cut})" if buf_cut else ""))

    logging.info("All tasks completed.")

if __name__ == "__main__":
    main()
