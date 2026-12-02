"""Second disjoint third of research-session verification group three.

The existing scenario definitions and assertions remain in part3.py; the
split driver selects alternating test definitions without changing their bodies.
"""

if __name__ == "__main__":
    from sys import argv

    from ci_serial_cases import script_group
    from research_sessions_split_runner import run

    if len(argv) == 1:
        run(3, half=2)
    else:
        group = script_group(("heavy", "remaining"))
        if group is not None:
            run(3, half=2, case_group=group)
