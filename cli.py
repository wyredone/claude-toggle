"""Switch from a console window. Used by the "Use ..." .bat launchers."""
import argparse
import os
import sys

import core
import models


def main(argv):
    parser = argparse.ArgumentParser(description="Switch Claude Desktop.")
    parser.add_argument("target", choices=("local", "claude"))
    parser.add_argument("--preset", choices=list(models.MODELS), default="legacy")
    parser.add_argument("--gpu", default="auto", help="auto, all, or a CUDA ID such as CUDA0")
    parser.add_argument("--context", type=int, choices=models.CONTEXTS, default=0,
                        help="context size for the local server")
    parser.add_argument("--fast", action="store_true", help="local model with thinking off")
    parser.add_argument("--keep-server", action="store_true",
                        help="leave the local server running when switching to Claude")
    parser.add_argument("--sandbox", metavar="FOLDER",
                        help="try it on a test folder; touches no processes")
    args = parser.parse_args(argv)

    if args.sandbox:
        config, system = core.ClaudeConfig(args.sandbox), core.DryRunSystem()
        print("SANDBOX: Claude and the server will not be touched.\n")
    else:
        config = core.ClaudeConfig(os.path.join(os.environ["LOCALAPPDATA"], "Claude-3p"))
        system = core.System()

    name = models.MODELS[args.preset]["label"] if args.target == "local" else "Claude (claude.ai)"
    print(f"Switch to {name}?\n")
    print("Claude Desktop will be force-closed and reopened. Anything it is working")
    print("on will stop, including Code sessions and their terminals.\n")
    try:
        answer = input("Type Y and press Enter to continue: ")
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer.strip().lower() != "y":
        print("Cancelled. Nothing was changed.")
        return 1

    try:
        if args.target == "local":
            core.switch_to_local(config, system, args.context, args.fast, print, args.preset, args.gpu)
        else:
            core.switch_to_claude(config, system, not args.keep_server, print)
    except Exception as e:  # keep the message on screen instead of a traceback
        print(f"\nThe switch did not finish: {e}")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
