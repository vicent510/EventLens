"""Deterministic synthetic enterprise telemetry with injected lateral-movement campaigns.

The generator writes the five LANL-format sources (``auth``, ``proc``, ``dns``, ``flows`` and
``redteam``) so that the whole pipeline can be exercised in a couple of minutes without the
11 GB LANL release. It is a *demonstration* dataset: the behaviours are simple and the
results it produces show how the system works, not how it performs on a real network.

What is simulated
-----------------
* **Users** with a home workstation, office hours and a small set of habitual servers.
  A small share of their accesses go to servers they have never used (benign novelty).
* **Machine accounts** (``WS001$``) renewing Kerberos tickets against the domain controllers.
* **Benign confounders** that look suspicious to naive rules:
  - a nightly backup sweep that touches every server from ``BKP01`` in a few minutes;
  - administrators who log on to many different hosts with NTLM and run PowerShell;
  - a new application server rolled out mid-test that many users reach for the first time.
* **Attack campaigns** (the labelled ``redteam`` rows). A compromised user workstation
  probes several new hosts with NTLM network logons, pivots to one of them, reuses a
  harvested administrator credential to reach more hosts and finishes on file and database
  servers. Each hop leaves process starts on the destination (``psexesvc.exe``, ``cmd.exe``,
  ``procdump.exe``...), DNS lookups and SMB/RPC network flows.

Times are relative seconds starting at 1, exactly like LANL.
"""
from dataclasses import dataclass
import gzip
from pathlib import Path
from random import Random

DAY = 86400
HOUR = 3600
DOMAIN = "CORP"

DEPARTMENT_SERVERS = {
    "finance": ("FS01", "DB01", "APP01", "MAIL01"),
    "engineering": ("FS02", "DB02", "APP02", "WEB01", "MAIL01"),
    "sales": ("FS03", "APP03", "WEB02", "MAIL01"),
    "operations": ("FS04", "DB03", "APP04", "MAIL01"),
}
SERVERS = sorted({server for group in DEPARTMENT_SERVERS.values() for server in group} | {"BKP01"})
DOMAIN_CONTROLLERS = ("DC01", "DC02")
NEW_SERVER = "APP05"

# First-order Markov chains of process starts. Each department has its own habits so the
# GRU has real structure to learn; attack tooling never appears in benign activity.
WORKSTATION_PROCESSES = {
    "explorer.exe": {"outlook.exe": 4, "chrome.exe": 4, "teams.exe": 3},
    "outlook.exe": {"chrome.exe": 3, "excel.exe": 3, "winword.exe": 2, "teams.exe": 2},
    "chrome.exe": {"chrome.exe": 4, "outlook.exe": 2, "excel.exe": 1, "teams.exe": 2},
    "teams.exe": {"outlook.exe": 3, "chrome.exe": 3, "excel.exe": 1},
    "excel.exe": {"excel.exe": 2, "outlook.exe": 2, "chrome.exe": 2, "winword.exe": 1},
    "winword.exe": {"outlook.exe": 3, "chrome.exe": 2, "acrord32.exe": 1},
    "acrord32.exe": {"outlook.exe": 2, "chrome.exe": 2},
}
DEPARTMENT_EXTRAS = {
    "finance": ("sap.exe", "excel.exe"),
    "engineering": ("code.exe", "python.exe", "git.exe", "ssh.exe"),
    "sales": ("crm.exe", "powerpnt.exe"),
    "operations": ("mstsc.exe", "putty.exe"),
}
SERVER_PROCESSES = {
    "FS": ("svchost.exe", "dfsrs.exe", "srvsvc.exe"),
    "DB": ("sqlservr.exe", "sqlagent.exe", "svchost.exe"),
    "APP": ("w3wp.exe", "java.exe", "svchost.exe"),
    "WEB": ("w3wp.exe", "nginx.exe", "svchost.exe"),
    "MAIL": ("store.exe", "msexchangetransport.exe", "svchost.exe"),
    "BKP": ("backup_agent.exe", "svchost.exe"),
    "DC": ("lsass.exe", "dns.exe", "svchost.exe"),
}
ADMIN_PROCESSES = ("powershell.exe", "mmc.exe", "cmd.exe", "taskmgr.exe")
ATTACK_PROCESSES = ("psexesvc.exe", "cmd.exe", "whoami.exe", "net.exe", "procdump.exe", "rundll32.exe")


@dataclass(frozen=True)
class User:
    account: str
    workstation: str
    department: str
    servers: tuple[str, ...]


@dataclass(frozen=True)
class Campaign:
    day: int
    hour: float
    phase_note: str


# Campaign calendar for the default 10-day dataset. With the proportional local schedule the
# warm-up ends on day 1, base models are first fitted on day 4, validation starts on day 7
# and the test period starts on day 8.5 (see ``eventlens.schedule.make_schedule``).
CAMPAIGNS = (
    Campaign(2, 11.0, "before the first model cut: unlabelled for training purposes"),
    Campaign(4, 10.5, "fusion training block"),
    Campaign(5, 14.0, "fusion training block"),
    Campaign(6, 11.0, "fusion training block"),
    Campaign(6, 15.5, "fusion training block"),
    Campaign(7, 15.0, "validation"),
    Campaign(8, 10.0, "validation"),
    Campaign(8, 16.0, "test"),
    Campaign(9, 11.0, "test"),
    Campaign(9, 15.0, "test"),
)


class Generator:
    def __init__(self, seed=7, days=10, users=120):
        self.random = Random(seed)
        self.days = days
        self.auth = []
        self.proc = []
        self.dns = []
        self.flows = []
        self.labels = []
        departments = sorted(DEPARTMENT_SERVERS)
        self.users = []
        for index in range(1, users + 1):
            department = departments[index % len(departments)]
            pool = DEPARTMENT_SERVERS[department]
            habitual = tuple(sorted(self.random.sample(pool, k=min(len(pool), self.random.randint(2, 4)))))
            self.users.append(User(f"U{index:03d}@{DOMAIN}", f"WS{index:03d}", department, habitual))
        self.admins = [(f"ADM{index:02d}@{DOMAIN}", f"ADMWS{index:02d}") for index in range(1, 4)]
        self.workstations = [user.workstation for user in self.users]

    # -- primitive writers -------------------------------------------------------------
    def logon(self, time, account, source, destination, *, auth="Kerberos", logon="Network",
              orientation="LogOn", result="Success", label=False):
        time = max(1, int(time))
        self.auth.append((time, account, account, source, destination, auth, logon, orientation, result))
        if label:
            self.labels.append((time, account, source, destination))
        return time

    def process(self, time, account, host, name, action="Start"):
        self.proc.append((max(1, int(time)), account, host, name, action))

    def lookup(self, time, source, destination):
        self.dns.append((max(1, int(time)), source, destination))

    def flow(self, time, source, destination, port, *, duration=None, packets=None, size=None):
        duration = self.random.randint(0, 40) if duration is None else duration
        packets = self.random.randint(4, 300) if packets is None else packets
        size = packets * self.random.randint(80, 1400) if size is None else size
        source_port = self.random.randint(49152, 65535)
        self.flows.append((max(1, int(time)), duration, source, source_port, destination, port, 6, packets, size))

    def access(self, time, account, source, destination, *, port=445, auth="Kerberos", logon="Network",
               result="Success", label=False):
        """One remote access with its DNS lookup, network flow and optional logoff."""
        self.lookup(time - self.random.randint(1, 3), source, destination)
        time = self.logon(time, account, source, destination, auth=auth, logon=logon, result=result, label=label)
        if result == "Success":
            self.flow(time, source, destination, port)
            if self.random.random() < 0.6:
                self.logon(time + self.random.randint(30, 1800), account, source, destination,
                           auth=auth, logon=logon, orientation="LogOff")
        return time

    # -- benign behaviour ----------------------------------------------------------------
    def machine_accounts(self):
        hosts = self.workstations + [workstation for _, workstation in self.admins] + SERVERS
        for host in hosts:
            account = f"{host}$@{DOMAIN}"
            time = self.random.randint(1, 1800)
            while time < self.days * DAY:
                self.logon(time, account, host, self.random.choice(DOMAIN_CONTROLLERS), orientation="TGS")
                time += 1800 + self.random.randint(-120, 120)

    def workstation_session(self, user, start, end):
        chain = dict(WORKSTATION_PROCESSES)
        extras = DEPARTMENT_EXTRAS[user.department]
        current = "explorer.exe"
        self.process(start, user.account, user.workstation, current)
        time = start
        while time < end:
            time += self.random.expovariate(1 / 600)
            options = chain.get(current, {"chrome.exe": 1})
            if self.random.random() < 0.2:
                current = self.random.choice(extras)
            else:
                current = self.random.choices(list(options), weights=list(options.values()))[0]
            self.process(time, user.account, user.workstation, current)
            if self.random.random() < 0.5:
                self.process(time + self.random.randint(60, 3000), user.account, user.workstation, current, "End")

    def user_day(self, user, day):
        arrival = day * DAY + int(self.random.gauss(8.5, 0.5) * HOUR)
        departure = day * DAY + int(self.random.gauss(17.5, 0.6) * HOUR)
        self.logon(arrival, user.account, user.workstation, user.workstation,
                   auth="Negotiate", logon="Interactive")
        self.logon(arrival + 2, user.account, user.workstation, DOMAIN_CONTROLLERS[0], orientation="TGT")
        self.workstation_session(user, arrival + 5, departure)
        for _ in range(self.random.randint(12, 30)):
            time = self.random.randint(arrival + 60, departure)
            if self.random.random() < 0.03:
                destination = self.random.choice([s for s in SERVERS if s not in user.servers])
            else:
                destination = self.random.choice(user.servers)
            result = "Fail" if self.random.random() < 0.02 else "Success"
            port = 445 if destination.startswith(("FS", "BKP")) else 443 if destination.startswith(
                ("WEB", "APP")) else 1433 if destination.startswith("DB") else 25
            self.access(time, user.account, user.workstation, destination, port=port, result=result)
        if day == self.days - 1:
            # New application server rolled out on the last morning: many first-time accesses.
            if self.random.random() < 0.6:
                time = day * DAY + int(self.random.uniform(9.5, 11.5) * HOUR)
                self.access(time, user.account, user.workstation, NEW_SERVER, port=443)
        self.logon(departure, user.account, user.workstation, user.workstation,
                   auth="Negotiate", logon="Interactive", orientation="LogOff")

    def servers(self):
        for server in SERVERS + list(DOMAIN_CONTROLLERS) + [NEW_SERVER]:
            kind = server.rstrip("0123456789")
            names = SERVER_PROCESSES.get(kind, ("svchost.exe",))
            start = (self.days - 1) * DAY if server == NEW_SERVER else 1
            time = start + self.random.randint(1, 900)
            while time < self.days * DAY:
                self.process(time, f"SYSTEM@{server}", server, self.random.choice(names))
                time += self.random.randint(300, 1800)

    def backup(self, day):
        time = day * DAY + HOUR + self.random.randint(0, 300)
        for server in SERVERS + list(DOMAIN_CONTROLLERS):
            if server == "BKP01":
                continue
            time += self.random.randint(10, 40)
            self.access(time, f"SVC_BACKUP@{DOMAIN}", "BKP01", server, port=445, auth="NTLM")
            self.process(time + 2, f"SVC_BACKUP@{DOMAIN}", server, "backup_agent.exe")

    def administrators(self, day):
        targets = SERVERS + list(DOMAIN_CONTROLLERS) + self.workstations
        for account, workstation in self.admins:
            for _ in range(self.random.randint(4, 12)):
                time = day * DAY + self.random.randint(int(8.5 * HOUR), int(18 * HOUR))
                destination = self.random.choice(targets)
                logon = self.random.choice(("Network", "RemoteInteractive"))
                self.access(time, account, workstation, destination, port=self.random.choice((445, 3389, 5985)),
                            auth="NTLM" if logon == "Network" else "Negotiate", logon=logon)
                self.process(time + self.random.randint(3, 30), account, destination,
                             self.random.choice(ADMIN_PROCESSES))

    # -- attacks -----------------------------------------------------------------------
    def hop(self, time, account, source, destination):
        """An attacker logon plus the tooling and traffic it leaves behind."""
        if self.random.random() < 0.15:
            self.access(time - self.random.randint(5, 30), account, source, destination,
                        port=445, auth="NTLM", result="Fail", label=True)
        time = self.access(time, account, source, destination, port=445, auth="NTLM", label=True)
        self.flow(time + 1, source, destination, 135, packets=self.random.randint(10, 60))
        delay = time
        for name in self.random.sample(ATTACK_PROCESSES, k=self.random.randint(2, 4)):
            delay += self.random.randint(3, 40)
            self.process(delay, account, destination, name)
        return time

    def campaign(self, campaign):
        victim = self.random.choice(self.users)
        admin_account, _ = self.random.choice(self.admins)
        time = campaign.day * DAY + int(campaign.hour * HOUR)
        # Initial foothold: suspicious tooling on the victim's own workstation.
        for name in ("powershell.exe", "rundll32.exe"):
            time += self.random.randint(20, 120)
            self.process(time, victim.account, victim.workstation, name)
        # Stage 1: discovery and first lateral moves from the victim workstation.
        candidates = [host for host in self.workstations if host != victim.workstation]
        candidates += [server for server in SERVERS if server not in victim.servers]
        stage_one = self.random.sample(candidates, k=self.random.randint(4, 7))
        for destination in stage_one:
            time += self.random.randint(15, 140)
            self.hop(time, victim.account, victim.workstation, destination)
        # Stage 2: pivot with a harvested administrator credential.
        pivot = self.random.choice(stage_one)
        time += self.random.randint(600, 1800)
        stage_two = self.random.sample([h for h in candidates if h != pivot], k=self.random.randint(3, 6))
        for destination in stage_two:
            time += self.random.randint(30, 240)
            self.hop(time, admin_account, pivot, destination)
        # Stage 3: collection on file and database servers.
        second = self.random.choice(stage_two)
        time += self.random.randint(900, 2400)
        targets = [server for server in SERVERS if server.startswith(("FS", "DB")) and server != second]
        for destination in self.random.sample(targets, k=self.random.randint(2, 4)):
            time += self.random.randint(60, 300)
            self.hop(time, admin_account, second, destination)
            self.flow(time + 30, destination, second, self.random.randint(49152, 65535),
                      duration=self.random.randint(60, 400), packets=self.random.randint(2000, 9000))

    # -- driver ------------------------------------------------------------------------
    def generate(self):
        self.machine_accounts()
        self.servers()
        for day in range(self.days):
            for user in self.users:
                self.user_day(user, day)
            self.backup(day)
            self.administrators(day)
        for campaign in CAMPAIGNS:
            if campaign.day < self.days:
                self.campaign(campaign)
        return self

    def write(self, folder):
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        tables = {
            "auth": self.auth, "proc": self.proc, "dns": self.dns,
            "flows": self.flows, "redteam": self.labels,
        }
        for name, rows in tables.items():
            temporary = folder / f".{name}.txt.gz.tmp"
            with gzip.open(temporary, "wt", encoding="utf-8", newline="") as stream:
                for row in sorted(rows, key=lambda values: (values[0], *map(str, values[1:]))):
                    stream.write(",".join(map(str, row)) + "\n")
            temporary.replace(folder / f"{name}.txt.gz")
        return {name: len(rows) for name, rows in tables.items()}


def generate(folder, *, seed=7, days=10, users=120):
    """Write the synthetic dataset to ``folder`` and return the number of rows per source."""
    return Generator(seed, days, users).generate().write(folder)
