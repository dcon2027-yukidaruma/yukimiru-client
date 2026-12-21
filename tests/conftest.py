def pytest_addoption(parser):
    parser.addoption(
        "--collector-mode",
        choices=("integration", "e2e"),
        default="integration",
        help="exercise the collector in-process or through the CLI",
    )
