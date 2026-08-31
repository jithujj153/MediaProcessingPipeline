"""`python -m mediaq.worker` runs the supervisor (N child workers), not a
single worker directly — see docker/worker.Dockerfile."""

from mediaq.worker.supervisor import main

if __name__ == "__main__":
    main()
