"""Checks-only polling by default, or explicit serve and investigate commands."""

import argparse
import asyncio
import json

import logging

from pydantic import TypeAdapter, PositiveInt

from clanker_on_call.config import get_setting, load_checks, load_schedule
from clanker_on_call.monitoring.scheduler import Scheduler


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    interval = TypeAdapter(PositiveInt).validate_python(get_setting("CHECK_INTERVAL", "3600"))
    checks = load_checks()
    schedules = {check.name: load_schedule(check.name, interval) for check in checks}

    def record(result):
        logging.info("%s %s", result.check, result.status.value)

    asyncio.run(Scheduler(checks, schedules).run(record))


def cli(argv=None):
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command")
    serve = commands.add_parser("serve", help="Poll and serve the private dashboard")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)
    manual = commands.add_parser("investigate", help="Run one provider-backed read-only investigation")
    manual.add_argument("summary")
    manual.add_argument("--incident-id", help="Link the investigation to an existing incident UUID")
    manual.add_argument("--guidance", default="", help="Trusted operator guidance only. Never paste alerts here.")
    commands.add_parser("doctor", help="Check configuration and perform read-only probes without inference")
    settings = commands.add_parser("config", help="Check the settings file without contacting services")
    settings.add_argument("action", choices=["check"])
    notify = commands.add_parser("notify", help="Check outbound notification delivery")
    notify.add_argument("action", choices=["test", "test-redeploy"])
    for command in (serve, manual, notify):
        delivery = command.add_mutually_exclusive_group()
        delivery.add_argument("--beta", action="store_true", help="Use only the beta Slack webhook")
        if command is not notify:
            delivery.add_argument("--no-notify", action="store_true", help="Disable Slack delivery")
    tools = commands.add_parser("tools", help="Inspect or run a read-only diagnostic")
    actions = tools.add_subparsers(dest="action", required=True)
    actions.add_parser("list", help="List enabled capabilities without contacting services")
    run = actions.add_parser("run", help="Print one JSON observation")
    run.add_argument("name")
    run.add_argument("--args", default="{}", metavar="JSON", help="Tool input object")
    auth = commands.add_parser("auth", help="Manage local ChatGPT sign-in")
    auth_actions = auth.add_subparsers(dest="action", required=True)
    for action in ("login", "status", "logout"):
        auth_actions.add_parser(action)
    provision = auth_actions.add_parser("provision", help="Sign in for a trusted remote Clanker container")
    provision.add_argument("--host", required=True, help="SSH destination, e.g. user@nas")
    models = commands.add_parser("models", help="Discover ChatGPT plan models")
    models.add_argument("action", choices=["list"])
    args = parser.parse_args(argv)
    webhook = "BETA_SLACK_WEBHOOK_URL" if getattr(args, "beta", False) else "SLACK_WEBHOOK_URL"
    if args.command == "notify":
        from clanker_on_call.notifications import DeliveryError, send_test
        from clanker_on_call.notifications.slack import SlackWebhook
        import sys

        if args.action == "test-redeploy":
            if not args.beta:
                parser.error("notify test-redeploy requires --beta")
            from clanker_on_call.notifications.rehearsal import rehearse_redeploy
            send_test = rehearse_redeploy

        # HTTP request logs include the secret webhook path.
        logging.getLogger("httpx2").setLevel(logging.WARNING)
        try:
            asyncio.run(send_test(SlackWebhook(get_setting(webhook))))
        except DeliveryError as error:
            print(str(error), file=sys.stderr)
            return 1
        print("Slack accepted the test message. Check the channel and phone notification.")
        return 0
    if args.command == "auth" and args.action == "provision":
        from clanker_on_call.providers.provision import provision as provision_session
        return provision_session(args.host)
    if args.command in {"auth", "models"}:
        from clanker_on_call.providers.chatgpt import command
        return command(args.action)
    if not args.command:
        return main()

    if args.command == "config":
        from clanker_on_call.config_check import check, report
        return report(check())
    if args.command in {"doctor", "tools"}:
        from clanker_on_call.diagnostics import diagnose
        return asyncio.run(diagnose(args))

    from clanker_on_call.runtime import Runtime
    from clanker_on_call.incidents.models import Incident

    logging.basicConfig(level=logging.INFO)
    logging.getLogger("httpx2").setLevel(logging.WARNING)
    runtime = Runtime()
    runtime.suppress_notifications = args.no_notify
    runtime.webhook_setting = webhook
    if args.beta:
        runtime.notification_provider()  # Validate enabled delivery before starting a run.
    if args.command == "investigate":
        result = asyncio.run(runtime.run(Incident("manual", "tv-guide", args.summary),
                                         guidance=args.guidance, incident_id=args.incident_id))
        print(json.dumps(result, indent=2))
        return 0 if result["reason"] == "completed" else 1

    import uvicorn
    from clanker_on_call.web import dashboard

    local = args.host in {"127.0.0.1", "::1", "localhost"}
    uvicorn.run(dashboard(runtime, local=local), host=args.host, port=args.port,
                access_log=False, proxy_headers=False)


def entrypoint():
    from clanker_on_call.config import SettingError
    from clanker_on_call.providers.chatgpt import AuthError
    import httpx2
    import jwt
    import sys

    from clanker_on_call.settings_file import file_reason

    try:
        return cli()
    except (AuthError, SettingError) as error:
        print(str(error), file=sys.stderr)
    except OSError as error:
        # A path and a reason are safe to show. File contents never reach this message.
        where = f" at {error.filename}" if error.filename else ""
        print(f"Command failed: {type(error).__name__}{where}: {file_reason(error)}. "
              "Run `python -m clanker_on_call config check` for every configuration problem.", file=sys.stderr)
    except (httpx2.HTTPError, jwt.PyJWTError, ValueError, KeyError, TypeError) as error:
        # OAuth errors may include credentials or callback parameters.
        print(f"Command failed ({type(error).__name__}). Check configuration and auth status.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(entrypoint())
