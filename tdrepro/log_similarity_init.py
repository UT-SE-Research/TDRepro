#from generating_reproducing_script import extract_block 
from get_similarity_score_stacktrace import semantic_similarity_score, sanitize_stacktrace
import sys
import re
import csv

# Frames printed by delay-injection tools; a normal test run never prints them
TOOL_FRAME_RE = re.compile(r"edu\.utexas\.ece\.flakesync\.|edu\.gmu\.swe\.flaky\.")
# A line that starts an exception: "pkg.SomeException: msg", "Caused by: ...", 'Exception in thread "x" ...'
EXCEPTION_LINE_RE = re.compile(r'^\s*(?:Exception in thread "[^"]*"\s*)?(?:Caused by:\s*)?'
                               r'(?:[a-zA-Z_$][\w$]*\.)+[A-Z][\w$]*(?:Exception|Error|Throwable)\b')
STACK_LINE_RE = re.compile(r"^\s*(?:at\s|\.\.\.\s*\d+\s+more|Caused by:)")
# Application log lines (logback/log4j/slf4j/java.util.logging); Maven's own "[INFO] ..." lines are kept
APP_LOG_LINE_RES = [
    re.compile(r"^\s*\d{4}-\d{2}-\d{2}[ T]\d{1,2}:\d{2}:\d{2}"),                      # 2026-10-11 17:38:06.763 INFO ...
    re.compile(r"^\s*\d{1,2}:\d{2}:\d{2}[.,]\d+"),                                      # 17:31:40.989 [thread] ERROR ...
    re.compile(r"^\s*\[[^\]]+\]\s+(?:TRACE|DEBUG|INFO|WARN|WARNING|ERROR|FATAL)\s"),     # [main] INFO org.eclipse.jetty ...
    re.compile(r"^\s*[A-Z][a-z]{2} \d{1,2}, \d{4} \d{1,2}:\d{2}:\d{2} (?:AM|PM)\b"),    # Oct 11, 2026 7:32:26 PM com.hazelcast...
    re.compile(r"^\s*(?:SEVERE|WARNING|INFO|CONFIG|FINE|FINER|FINEST): "),               # INFO: Loading 'hazelcast.xml'
    re.compile(r"^\s*(?:SLF4J|log4j):"),
]
# A cluster membership block printed by Hazelcast without a logger prefix:
#   "Members [1] {" / "Members {size:1, ver:1} [", then "Member [IP]:port - uuid this" lines, then "}" or "]"
MEMBERS_START_RE = re.compile(r"^\s*Members\s*(?:\[\d+\]\s*\{|\{size:.*\[)\s*$")
MEMBERS_END_RE = re.compile(r"^\s*[}\]]\s*$")
# Values that differ on every run: random ids/UUIDs and epoch-millisecond timestamps
VOLATILE_VALUE_RES = [
    (re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"), "<ID>"),
    (re.compile(r"\b[0-9a-fA-F]{32}\b"), "<ID>"),
    (re.compile(r"\b1\d{12}\b"), "<TIME>"),
]


def removeUnnecessaryParts(log_text):
    """
    Remove text that is not part of the test failure, so that two logs of the same failure compare as similar:
      * stack traces printed by a delay-injection tool before the test result (e.g. FlakeSync's agent prints
        "java.lang.InterruptedException: sleep interrupted ... at edu.utexas.ece.flakesync.agent.Utility.delay")
      * single tool frames inside the test failure's own stack trace
      * application log lines (timestamps, thread names, IP addresses, ports)
      * Hazelcast cluster membership blocks ("Members [1] { ... }")
    and replace values that differ on every run (random ids, UUIDs, epoch-millisecond times) with placeholders
    """
    if not isinstance(log_text, str):
        log_text = "\n".join(log_text)
    lines = log_text.splitlines()
    kept = []
    seen_test_result = False
    i = 0
    while i < len(lines):
        line = lines[i]
        if "<<< FAILURE" in line or "<<< ERROR" in line or "Tests run:" in line:
            seen_test_result = True
        # an exception printed before the test result whose stack trace contains a tool frame: drop it all
        if not seen_test_result and EXCEPTION_LINE_RE.match(line):
            j = i + 1
            while j < len(lines) and STACK_LINE_RE.match(lines[j]):
                j += 1
            if any(TOOL_FRAME_RE.search(l) for l in lines[i:j]):
                i = j
                continue
        # a Hazelcast membership block: drop it up to its closing bracket
        if MEMBERS_START_RE.match(line):
            j = i + 1
            while j < len(lines) and j - i <= 50 and not MEMBERS_END_RE.match(lines[j]):
                j += 1
            if j < len(lines) and MEMBERS_END_RE.match(lines[j]):
                i = j + 1
                continue
        if TOOL_FRAME_RE.search(line) or any(rx.match(line) for rx in APP_LOG_LINE_RES):
            i += 1
            continue
        kept.append(line)
        i += 1
    cleaned = "\n".join(kept)
    for rx, placeholder in VOLATILE_VALUE_RES:
        cleaned = rx.sub(placeholder, cleaned)
    return cleaned

def extract_block(path, test):
    test_class = test.split("#", 1)[0]
    
    #make sure that we always get the correct test class name
    parts = test_class.split(".")
    if len(parts) > 1 and parts[-1][:1].islower():
        parts.pop()  # remove the last part if it starts with a lowercase letter
    test_class = ".".join(parts)

    start_re = re.compile(fr"Running {test_class}")
    end_re   = re.compile(r"There are test failures")
    drop_re  = re.compile(r'^\s*at\s+(org\.junit|org\.apache\.maven\.surefire|java.base)')
    compile_fail_re = re.compile(r"COMPILATION ERROR")

    saw_compile_failure = False
    buf = []

    in_block = False

    with open(path) as f:
        for line in f:

            if compile_fail_re.search(line):
                saw_compile_failure = True
            if not in_block and start_re.search(line):
                in_block = True
            if in_block:
                if end_re.search(line):
                    break
                if drop_re.match(line):
                    continue

                buf.append(line.rstrip("\n"))
                # print(line, end="")

    # if the stacktrace contains "Time elapsed: __ s(ec)" then remove that part
    #buf = [line for line in buf if not re.search(r'Time elapsed: \d+\.\d+ s', line)] #we just want to remove the part from line, not the whole line
    buf = [re.sub(r'Time\s+elapsed:?\s*\d+(?:\.\d+)?\s*(?:s|sec)\b', '', line) for line in buf]


    # # also remove the "Total time:  11.854 s" and "Finished at: 2024-01-30T16:00:00" from the stacktrace
    buf = [re.sub(r'Total time: \s+\d+\.\d+ s', '', line) for line in buf]
    buf = [re.sub(r'Finished at:\s*\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:[+-]\d{2}:\d{2})?', '', line) for line in buf]

    return buf, saw_compile_failure

def save_log_into_a_file(filtered_fail_log_txt):
    #print("HI ***")
    fail_log_csv="tmp-rq2-log.csv"
    cleaned_fail_log = [line for line in filtered_fail_log_txt if line.strip()]

    # 2) drop lines that are just “[INFO]” (with optional spaces)
    info_only = re.compile(r'^\[INFO\]\s*$')
    cleaned_fail_log = [line for line in cleaned_fail_log if not info_only.match(line)]
    #print("fail cleaned=", cleaned_fail_log)

    #big_block = "\n".join(filtered_fail_log_txt)
    big_block_fail_log = "\n".join(cleaned_fail_log)

    with open(fail_log_csv, "w", newline="") as fw:
        writer = csv.writer(fw,
                        delimiter=",",
                        quoting=csv.QUOTE_MINIMAL)      # wrap everything in quotes
        writer.writerow(["Failure"])
        writer.writerow([big_block_fail_log]) 

def read_panda(baseline_csv, mvn_test_log_csv):
    import pandas as pd
    # Read the CSV file
    print(baseline_csv)
    df_baseline = pd.read_csv(baseline_csv)
    baseline_failures = df_baseline['Failure'].dropna().tolist()

    df_mvn_test_log = pd.read_csv(mvn_test_log_csv)
    
    # Display only the failure message (excluding the header)
    return baseline_failures, df_mvn_test_log['Failure'][0]

if __name__ == "__main__":
    _, baseline_log, maven_test_run_log_full, test_name = sys.argv
    #print("((((-====",_, baseline_log, maven_test_run_log_full, test_name)
    mvn_fail_log_by_this_script, saw_compile_failure = extract_block(maven_test_run_log_full, test_name)
    # ADDED — this entire new block:
    if saw_compile_failure:
        print("[INFO] Compile failure detected in this run; skipping similarity check, treating as MisMatched.")
        print("MisMatched (compile failure)")
        sys.exit(0)
     
    save_log_into_a_file(mvn_fail_log_by_this_script)

    #tmp-rq2-log.csv baseline_log
    baseline_failures, mvn_log_now = read_panda(baseline_log, "tmp-rq2-log.csv")
    #print(f"Found {len(baseline_failures)} baseline failure(s) to check against.")

    mvn_log_raw = mvn_log_now
    mvn_log_now = sanitize_stacktrace(mvn_log_now)
    
    matched = False
    for idx, baseline in enumerate(baseline_failures):
        print(f"--- Checking baseline failure #{idx + 1} ---")

        # 1) Compare the two logs after removing the parts that are not about the failure
        cleaned_score = semantic_similarity_score(sanitize_stacktrace(removeUnnecessaryParts(baseline)),
                                                  sanitize_stacktrace(removeUnnecessaryParts(mvn_log_raw)))
        print("***cleaned_score=", cleaned_score)
        if cleaned_score is not None and cleaned_score >= 0.9:
            print(f"Matched (cleaned logs, against baseline failure #{idx + 1})")
            matched = True
            break

        # 2) Otherwise compare the full logs, as before
        baseline = sanitize_stacktrace(baseline)
        print("***mvn_log=", mvn_log_now)
        print("***baseline_log=", baseline)

        score = semantic_similarity_score(baseline, mvn_log_now)
        print("***score=", score)

        if score >= 0.9:
            print(f"Matched (against baseline failure #{idx + 1})")
            matched = True
            break  # stop at the first match; remove this if you want to check all and report every match

    if not matched:
        print("MisMatched (no baseline failure matched)")

    '''print("mvn_log=", mvn_log_now)
    print("baseline_log= ", baseline)
    score = semantic_similarity_score(baseline, mvn_log_now)
    print("score=", score)
    if score >= 0.9:
        print("Matched")
    else:
        print("MisMatched")'''