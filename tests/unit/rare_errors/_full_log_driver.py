import resource
import sys

from baudolo.output import lasting_output

EXIT_CODE = 7

if __name__ == "__main__":
    resource.setrlimit(resource.RLIMIT_FSIZE, (0, resource.RLIM_INFINITY))
    with lasting_output():
        print("a volume was saved", flush=True)
        print("a volume failed, free the disk and retry", file=sys.stderr, flush=True)
    raise SystemExit(EXIT_CODE)
