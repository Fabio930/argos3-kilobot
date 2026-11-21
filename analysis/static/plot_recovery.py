import csv_results as CSVres
import os
import argparse

##################################################################################
# adjust the main function to plot the recovery data
##################################################################################
def main():
    parser = argparse.ArgumentParser(description="Plot recovery data with optional protocol/Tm exclusions.")
    parser.add_argument("--exclude-protocols", default="", help="Comma-separated protocol IDs to exclude (e.g. P.0,O.2.0)")
    parser.add_argument("--exclude-tm", default="", help="Comma-separated Tm values to exclude (e.g. 60,120)")
    parser.add_argument("--short", default="", help="Use short plot layout when set to 's'")
    parser.add_argument("--data", default=None, help="Folder with proc_data, msgs_data, ... (default: proc_data/static if there, else the current folder)")
    args = parser.parse_args()
    CSVres.DATA_DIR = args.data
    exclude_protocols = [s.strip() for s in args.exclude_protocols.split(",") if s.strip()]
    exclude_tm = [s.strip() for s in args.exclude_tm.split(",") if s.strip()]
    short = [s.strip() for s in args.short.split(",") if s.strip()]
    use_short = "s" in short
    use_pareto = "p" in short

    csv_res = CSVres.Data()
    if use_short or use_pareto:
        csv_res._assign_config("short_plot_config.json")
    if exclude_protocols or exclude_tm:
        csv_res.apply_plot_overrides(
            ["recovery"],
            exclude_protocols=exclude_protocols or None,
            exclude_tm=exclude_tm or None,
        )
    for base in csv_res.bases:
        if base.split('/')[-1] == "rec_data":
            for file in sorted(os.listdir(base)):
                if "images" not in file and file.split('_')[0][0] != '.':
                    file_path=os.path.join(base, file)
                    if "recovery_data" in file:
                        data = csv_res.read_fitted_recovery_csv(file_path)
                        if use_short:
                            csv_res.plot_recovery_short(data)
                        elif use_pareto:
                            csv_res.plot_recovery_pareto(data)
                        else:
                            csv_res.plot_recovery(data)
                            
##################################################################################
if __name__ == "__main__":
    main()
