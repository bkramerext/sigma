"""Third disjoint group of research-session verification part three.

The existing scenario definitions and assertions remain in part3.py.
"""

if __name__ == "__main__":
    from sys import argv

    from ci_serial_cases import script_group
    from research_sessions_split_runner import run

    if len(argv) == 1:
        run(3, half=3)
    else:
        group = script_group(("heavy", "remaining"))
        if group is not None:
            run(3, half=3, case_group=group)
