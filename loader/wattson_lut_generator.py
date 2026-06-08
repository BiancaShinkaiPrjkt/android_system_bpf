#!/usr/bin/env python3
import argparse
import csv
import os
import sys
import re

def get_policy_to_cluster_map(base_dir, soc_name):
    policies = set()
    csv_1d = os.path.join(base_dir, soc_name, "cpu_1d.csv")
    csv_2d = os.path.join(base_dir, soc_name, "cpu_2d.csv")

    if os.path.exists(csv_1d):
        with open(csv_1d, newline='') as f:
            reader = csv.DictReader(f)
            for row in reader:
                policies.add(int(row['policy']))

    if os.path.exists(csv_2d):
        with open(csv_2d, newline='') as f:
            reader = csv.DictReader(f)
            for row in reader:
                policies.add(int(row['policy']))

    sorted_pols = sorted(list(policies))
    return {pol: i for i, pol in enumerate(sorted_pols)}

def load_constants(header_path):
    constants = {
        'MAX_FREQS_PER_POLICY': 32,
        'FREQ_STRIDE': 32,
        'TOTAL_LUT_ENTRIES': 4096,
        'DSU_CSV_POLICY': 255,
        'DSU_POLICY': 9,
        'NO_DEPENDENCY': -1,
        'MAX_POLICIES': 4,
        'MAX_POLICY_IDS': 10,
    }
    constants['MAX_FREQUENCIES'] = constants['MAX_FREQS_PER_POLICY']
    constants['CLUSTER_STRIDE'] = constants['FREQ_STRIDE'] * constants['FREQ_STRIDE']

    if os.path.exists(header_path):
        sys.stderr.write(f"Wattson: Loaded constants from {header_path}\n")
        with open(header_path, "r") as f:
            for line in f:
                if line.startswith("#define"):
                    parts = line.split()
                    if len(parts) >= 3:
                        try:
                            val_str = parts[2]
                            if val_str.startswith("0x"):
                                val = int(val_str, 16)
                            else:
                                val = int(val_str)
                            constants[parts[1]] = val
                        except ValueError:
                            pass
    else:
        sys.stderr.write(f"Wattson: Failed to find {header_path}, using defaults\n")

    # Update aliases and dependent values
    if 'MAX_FREQS_PER_POLICY' in constants:
        constants['MAX_FREQUENCIES'] = constants['MAX_FREQS_PER_POLICY']
    constants['CLUSTER_STRIDE'] = constants['FREQ_STRIDE'] * constants['FREQ_STRIDE']
    return constants

def parse_arguments():
    parser = argparse.ArgumentParser(description="Generate Rust power curves for Wattson.")
    parser.add_argument("inputs", nargs="+", help="All available curve CSV files from Perfetto")
    parser.add_argument("--out", required=True, help="Output Rust file path")
    return parser.parse_args()

def load_curves(base_dir, soc_name, constants, policy_to_cluster):
    TOTAL_LUT_ENTRIES = constants['TOTAL_LUT_ENTRIES']
    MAX_FREQUENCIES = constants['MAX_FREQUENCIES']
    CLUSTER_STRIDE = constants['CLUSTER_STRIDE']

    active_arr = [10000] * TOTAL_LUT_ENTRIES
    idle_arr = [1000] * TOTAL_LUT_ENTRIES

    no_dep = constants.get('NO_DEPENDENCY', -1)
    dsu_policy = constants.get('DSU_POLICY_IDX', 4)
    dsu_csv_policy = constants.get('DSU_CSV_POLICY', 255)
    max_policies = constants.get('MAX_CPUS', 8)
    max_policy_ids = constants.get('MAX_POLICY_IDS', 10)

    policy_dep_map = [no_dep] * max_policies

    csv_1d = os.path.join(base_dir, soc_name, "cpu_1d.csv")
    csv_2d = os.path.join(base_dir, soc_name, "cpu_2d.csv")

    def get_cluster(policy):
        return policy_to_cluster.get(policy, 0)

    policy_freqs = {}
    if os.path.exists(csv_1d):
        with open(csv_1d, newline='') as f:
            reader = csv.DictReader(f)
            for row in reader:
                policy = int(row['policy'])
                freq = int(row['freq_khz'])
                if policy not in policy_freqs:
                    policy_freqs[policy] = set()
                policy_freqs[policy].add(freq)

    if os.path.exists(csv_2d):
        with open(csv_2d, newline='') as f:
            reader = csv.DictReader(f)
            for row in reader:
                policy = int(row['policy'])
                freq = int(row['freq_khz'])
                dep_policy = int(row['dep_policy'])
                dep_freq = int(row['dep_freq'])

                if policy not in policy_freqs:
                    policy_freqs[policy] = set()
                policy_freqs[policy].add(freq)

                if dep_policy == dsu_csv_policy:
                    dep_policy = dsu_policy
                if policy < max_policies:
                    policy_dep_map[policy] = dep_policy

                if dep_policy not in policy_freqs:
                    policy_freqs[dep_policy] = set()
                policy_freqs[dep_policy].add(dep_freq)

    policy_freq_to_idx = {}
    num_freqs_arr = [0] * max_policy_ids
    freqs_khz_arr = [[0] * MAX_FREQUENCIES for _ in range(max_policy_ids)]

    for pol, freqs in policy_freqs.items():
        sorted_freqs = sorted(list(freqs))
        policy_freq_to_idx[pol] = {f: i for i, f in enumerate(sorted_freqs)}
        if pol < max_policy_ids:
            num_freqs_arr[pol] = len(sorted_freqs)
            for i, f in enumerate(sorted_freqs):
                if i < MAX_FREQUENCIES:
                    freqs_khz_arr[pol][i] = f

    precomputed_base_arr = [[0] * MAX_FREQUENCIES for _ in range(max_policies)]
    for pol in range(max_policies):
        cluster_idx = get_cluster(pol)
        for freq_idx in range(MAX_FREQUENCIES):
            precomputed_base_arr[pol][freq_idx] = cluster_idx * CLUSTER_STRIDE + freq_idx * MAX_FREQUENCIES

    # Populate active/idle curves using lut_index
    # 1D curves
    if os.path.exists(csv_1d):
        with open(csv_1d, newline='') as f:
            reader = csv.DictReader(f)
            for row in reader:
                policy = int(row['policy'])
                freq = int(row['freq_khz'])
                active = int(float(row['active']) * 1000)
                idle0 = int(float(row['idle0']) * 1000)

                freq_idx = policy_freq_to_idx[policy][freq]
                # For 1D, dep_idx is 0
                lut_idx = get_cluster(policy) * CLUSTER_STRIDE + freq_idx * MAX_FREQUENCIES
                if lut_idx < TOTAL_LUT_ENTRIES:
                    active_arr[lut_idx] = active
                    idle_arr[lut_idx] = idle0

    # 2D curves
    if os.path.exists(csv_2d):
        with open(csv_2d, newline='') as f:
            reader = csv.DictReader(f)
            for row in reader:
                policy = int(row['policy'])
                freq = int(row['freq_khz'])
                dep_policy = int(row['dep_policy'])
                dep_freq = int(row['dep_freq'])
                active = int(float(row['active']) * 1000)
                idle0 = int(float(row['idle0']) * 1000)

                if dep_policy == dsu_csv_policy:
                    dep_policy = dsu_policy

                freq_map = policy_freq_to_idx.get(policy)
                dep_freq_map = policy_freq_to_idx.get(dep_policy)

                if freq_map is None:
                    sys.stderr.write(f"Warning: Policy {policy} not found in frequency map while processing 2D curve.\n")
                    continue
                if dep_freq_map is None:
                    sys.stderr.write(f"Warning: Dep_policy {dep_policy} not found in frequency map while processing 2D curve.\n")
                    continue

                freq_idx = freq_map.get(freq)
                dep_idx = dep_freq_map.get(dep_freq)

                if freq_idx is None:
                    sys.stderr.write(f"Warning: Frequency {freq} not found for policy {policy} in 2D curve. Skipping entry.\n")
                    continue
                if dep_idx is None:
                    sys.stderr.write(f"Warning: Dependent frequency {dep_freq} not found for dep_policy {dep_policy} in 2D curve. Skipping entry.\n")
                    continue

                lut_idx = get_cluster(policy) * CLUSTER_STRIDE  + freq_idx * MAX_FREQUENCIES + dep_idx
                if lut_idx < TOTAL_LUT_ENTRIES:
                    active_arr[lut_idx] = active
                    idle_arr[lut_idx] = idle0

    return active_arr, idle_arr, policy_dep_map, num_freqs_arr, freqs_khz_arr, precomputed_base_arr

def main():
    args = parse_arguments()
    header_path = None
    for path in args.inputs:
        if path.endswith("bpf_wattson.h"):
            header_path = path
            break

    if not header_path:
        header_path = "system/bpfprogs/include/bpf_wattson.h"
        if not os.path.exists(header_path):
            script_dir = os.path.dirname(os.path.abspath(__file__))
            header_path = os.path.join(script_dir, "../../bpfprogs/include/bpf_wattson.h")

    constants = load_constants(header_path)
    TOTAL_LUT_ENTRIES = constants['TOTAL_LUT_ENTRIES']
    MAX_FREQUENCIES = constants['MAX_FREQUENCIES']

    soc_groups = {}
    for path in args.inputs:
        if not (path.endswith("cpu_1d.csv") or path.endswith("cpu_2d.csv")):
            continue
        parts = path.split(os.sep)
        if len(parts) < 2: continue
        soc_dir = parts[-2]
        soc_key = soc_dir
        if soc_key not in soc_groups:
            soc_groups[soc_key] = {"1d": None, "2d": None}

        if path.endswith("cpu_1d.csv"):
            soc_groups[soc_key]["1d"] = path
        elif path.endswith("cpu_2d.csv"):
            soc_groups[soc_key]["2d"] = path

    max_policies = constants.get('MAX_CPUS', 8)
    max_policy_ids = constants.get('MAX_POLICY_IDS', 10)
    with open(args.out, "w") as out:
        out.write("// Autogenerated Wattson LUT structures contiguously packed\n")
        out.write("#[repr(C)]\n")
        out.write("#[derive(Clone, Copy)]\n")
        out.write("pub struct SocLut {\n")
        out.write(f"    pub active_curves: [u32; {TOTAL_LUT_ENTRIES}],\n")
        out.write(f"    pub idle_curves: [u32; {TOTAL_LUT_ENTRIES}],\n")
        out.write(f"    pub policy_dep_map: [i32; {max_policies}],\n")
        out.write(f"    pub policy_to_cluster_idx: [u32; {max_policies}],\n")
        out.write(f"    pub num_freqs: [u32; {max_policy_ids}],\n")
        out.write(f"    pub freqs_khz: [[u32; {MAX_FREQUENCIES}]; {max_policy_ids}],\n")
        out.write(f"    pub precomputed_base: [[u32; {MAX_FREQUENCIES}]; {max_policies}],\n")
        out.write("}\n\n")

        luts = []
        for soc_key, files in soc_groups.items():
            base_path = os.path.dirname(os.path.dirname(files["1d"] or files["2d"]))
            policy_to_cluster = get_policy_to_cluster_map(base_path, soc_key)

            policy_to_cluster_arr = [0] * max_policies
            for pol, cl in policy_to_cluster.items():
                if pol < max_policies:
                    policy_to_cluster_arr[pol] = cl

            active, idle, dep_map, num_freqs, freqs_khz, precomputed_base = load_curves(base_path, soc_key, constants, policy_to_cluster)
            lut_name = soc_key.upper().replace("-", "").replace("_", "") + "_LUT"
            luts.append((soc_key, lut_name))

            out.write(f"pub const {lut_name}: SocLut = SocLut {{\n")
            out.write(f"    active_curves: {active},\n")
            out.write(f"    idle_curves: {idle},\n")
            out.write(f"    policy_dep_map: {dep_map},\n")
            out.write(f"    policy_to_cluster_idx: {policy_to_cluster_arr},\n")
            out.write(f"    num_freqs: {num_freqs},\n")
            out.write(f"    freqs_khz: {freqs_khz},\n")
            out.write(f"    precomputed_base: {precomputed_base},\n")
            out.write("};\n\n")

        if not luts:
            sys.stderr.write("ERROR: No Wattson SoC power curves were provided as input.\n")
            sys.exit(1)

        out.write("pub fn get_lut(model: &str) -> Option<&'static SocLut> {\n")
        out.write("    match model {\n")
        for soc_key, lut_name in luts:
            match_key = re.sub(r'[^a-zA-Z0-9]', '', soc_key.lower())
            out.write(f'        "{match_key}" => Some(&{lut_name}),\n')
        out.write("        _ => None,\n")
        out.write("    }\n")
        out.write("}\n")

    return 0

if __name__ == "__main__":
    sys.exit(main())
