"""Check that the TV guide export on the VM is running properly."""


class ExportCheck:
    def __init__(self, name, vm):
        self.name = name
        self.vm = vm

    def check(self):
        status = self.vm.export_status()
        if status["active_state"] == "activating":
            return True, "running now"

        problems = []
        if status["result"] != "success":
            problems.append(f"last run failed ({status['result']}, exit {status['exit_code']})")
        if not status["timer_active"]:
            problems.append("timer is not active")
        if not status["share_mounted"]:
            problems.append("share is not mounted")
        return not problems, "; ".join(problems) or f"last ran {status['last_finished'] or 'before boot'}"
