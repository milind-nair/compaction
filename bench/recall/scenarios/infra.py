"""Security, reliability and cost audit of a cloud + Kubernetes estate."""
from ._common import (Scenario, bash, chk, codes, dec, grep, hexid, jsonl_array, lit, num, pick,
                      read, rows)

NS = ["shop", "billing", "data", "ingest", "platform", "internal-tools"]
APPS = ["api", "worker", "scheduler", "gateway", "indexer", "exporter", "notifier", "webhooks", "reports", "sync"]


def kube_table(header, cols, mid=(), w=1.0):
    return rows(header, cols, mid=mid, w=w)


def pods(rng, i):
    app = "%s-%s" % (pick(rng, APPS), pick(rng, ["v1", "v2", "canary", "batch"]))
    return "%-15s %-28s %-9s %-9s %-10s %-10s %d" % (
        pick(rng, NS), "%s-%s-%s" % (app, hexid(rng, 8), hexid(rng, 5)),
        "%dm" % rng.choice([50, 100, 250, 500]), "%dm" % rng.choice([500, 1000, 2000]),
        "%dMi" % rng.choice([128, 256, 512]), "%dMi" % rng.choice([512, 1024, 2048]), rng.randrange(0, 3))


def sg_rows(rng, i):
    return "sg-0%s  %-26s ingress tcp %-5d from %s" % (
        hexid(rng, 8), "%s-%s-%d" % (pick(rng, APPS), pick(rng, ["int", "svc", "lb"]), i),
        rng.choice([443, 8080, 9090, 5432, 6379, 3000]),
        "10.%d.%d.0/%d" % (rng.randrange(4, 60), rng.randrange(255), rng.choice([20, 24])))


def volumes(rng, i):
    return "vol-0%s  %4d GiB  gp%d  available  detached %d days  tag:app=%s  $%.2f/mo" % (
        hexid(rng, 12), rng.choice([20, 50, 100, 200]), rng.choice([2, 3]), rng.randrange(31, 600),
        pick(rng, APPS), rng.uniform(1.6, 40))


def tfplan(header, mid=(), w=1.0):
    def row(rng, i):
        kind = pick(rng, ["aws_cloudwatch_log_group", "aws_ssm_parameter", "aws_sqs_queue", "aws_iam_policy"])
        name = "%s_%d" % (pick(rng, APPS), i)
        return ("  # %s.%s will be updated in-place\n  ~ resource \"%s\" \"%s\" {\n        id   = \"%s\"\n"
                "      ~ tags = {\n          ~ \"owner\" = \"%s\" -> \"%s\"\n        }\n    }" % (
                    kind, name, kind, name, hexid(rng, 12), pick(rng, ["core", "data", "web"]),
                    pick(rng, ["team-core", "team-data", "team-web"])))
    return rows(header, row, mid=mid, w=w)


def build(seed=71):
    s = Scenario("infra", "Cloud and Kubernetes configuration audit", seed)

    s.turn("start", "We have a customer security review in a few weeks. Audit our AWS and Kubernetes setup and tell me what would embarrass us. Read-only for now.",
           "I will stay read-only and work through identity, network, storage, data and workloads. The first pass with the scanner already shows several high severity items.",
           bash("prowler aws --severity high critical -M csv | head -n 400", rows(
               "findings (FAIL): critical=4 high=37 (account audit-prod)\npassing checks follow\nstatus,severity,service,check,resource",
               lambda r, i: "PASS,high,%s,%s,%s-%d" % (pick(r, ["ec2", "s3", "iam", "rds", "logs", "kms"]),
                                                  pick(r, ["encryption_disabled", "logging_disabled", "public_access_block_missing", "rotation_disabled", "imdsv1_allowed"]),
                                                  pick(r, APPS), i))),
           bash("aws sts get-caller-identity", "{\n  \"Account\": \"000000000000\",\n  \"Arn\": \"arn:aws:sts::000000000000:assumed-role/audit-readonly/session\"\n}\n"))

    s.turn("inventory", "First, what do we even have? Give me an inventory by service.",
           "It is a moderately sized estate with most of the compute in the cluster and a long tail of older resources. A few carry no owner tag at all.",
           bash("aws resourcegroupstaggingapi get-resources --output json | python audit/inventory.py", rows(
               "resources by type (with owner tag coverage)", lambda r, i: "arn:aws:%s:eu-west-1:000000000000:%s/%s-%d owner=%s" % (
                   pick(r, ["ec2", "sqs", "rds", "lambda", "elasticache", "ecr"]), pick(r, ["instance", "queue", "db", "function", "repository"]),
                   pick(r, APPS), i, pick(r, ["team-core", "team-data", "team-web", "-"])))))

    s.turn("s3", "Anything public in S3?",
           "One bucket is readable by anyone and it holds export files, which look like customer data. That is the most urgent item so far.",
           bash("for b in $(aws s3api list-buckets --query 'Buckets[].Name' --output text); do python audit/bucket_check.py $b; done", rows(
               "lumen-exports-prod            public=YES (ACL AllUsers:READ)  encryption=none  versioning=off  objects=18,204", lambda r, i: "lumen-%s-%s-%d  public=no  encryption=%s  versioning=%s  objects=%d" % (
                   pick(r, ["assets", "logs", "backups", "exports", "tmp"]), pick(r, ["staging", "dev", "prod"]), i,
                   pick(r, ["sse-s3", "sse-kms"]), pick(r, ["on", "off"]), r.randrange(10, 90000)))),
           bash("aws s3 ls s3://lumen-exports-prod --recursive | tail -n 200", rows(
               "", lambda r, i: "2026-11-%02d %02d:%02d %10d exports/%s/report-%s.csv" % (1 + i % 28, r.randrange(24), r.randrange(60), r.randrange(1000, 10 ** 7), pick(r, ["acct", "org"]) + "-%d" % r.randrange(400), hexid(r, 6)), w=0.7)))

    s.turn("apply_rule",
           "Important: nobody runs terraform apply from a laptop, including you. Every change goes through a PR and the pipeline, so we have a record for the auditors.",
           "Understood. I will only run plan locally and put all changes in pull requests for the pipeline to apply.",
           read(".github/workflows/terraform.yml", "name: terraform\non:\n  pull_request:\n  push:\n    branches: [main]\njobs:\n  plan:\n    steps:\n      - run: terraform plan -out=tf.plan\n  apply:\n    if: github.ref == 'refs/heads/main'\n    environment: prod-approval\n    steps:\n      - run: terraform apply tf.plan\n"),
           grep("backend|required_version", "infra/", rows(
               "infra/prod/backend.tf:2:  backend \"s3\" {", lambda r, i: "infra/modules/%s_%d/versions.tf:1:  required_version = \">= 1.%d\"" % (pick(r, APPS), i, r.randrange(4, 10)), w=0.3)))

    s.turn("iam", "Check IAM next, especially anything with wildcards.",
           "The CI deploy role can do anything to anything, and a few long-lived access keys have not been rotated in a very long time.",
           bash("python audit/iam_wildcards.py", rows(
               "role ci-deploy: policy deploy-all Action=\"*\" Resource=\"*\"  last_used=2026-12-08  trust=repo:*\n",
               lambda r, i: "role %s-%d: policy %s-inline Action=\"%s:%s\" Resource=\"arn:aws:%s:*:*:%s-*\"" % (
                   pick(r, APPS), i, pick(r, APPS), pick(r, ["s3", "sqs", "sns"]), pick(r, ["Get*", "List*", "SendMessage"]), pick(r, ["s3", "sqs"]), pick(r, NS)))),
           bash("aws iam generate-credential-report >/dev/null && aws iam get-credential-report --query Content --output text | base64 -d", rows(
               "user,access_key_1_active,access_key_1_last_rotated\nsvc-legacy-reports,true,2022-03-17T08:41:00Z",
               lambda r, i: "svc-%s-%d,%s,2026-%02d-%02dT%02d:00:00Z" % (pick(r, APPS), i, pick(r, ["true", "false"]), r.randrange(7, 12), r.randrange(1, 28), r.randrange(24)), w=0.7)))

    s.turn("network", "Network exposure: what's open to the internet?",
           "Besides the load balancers, a database security group accepts connections from anywhere. I will confirm which instance uses it.",
           bash("python audit/sg_open.py", kube_table(
               "open to 0.0.0.0/0:\nsg-0a91f3c7e2b4  prod-db-legacy   ingress tcp 5432\nsg-07c2aa9913de  public-alb       ingress tcp 443\n\nall rules", sg_rows)),
           bash("aws rds describe-db-instances", jsonl_array(
               {"matched": "sg-0a91f3c7e2b4 -> orders-legacy-db (publicly_accessible=true, engine=postgres 12.9, backup_retention_days=1, deletion_protection=false)"}, "instances",
               lambda r, i: {"id": "%s-db-%d" % (pick(r, APPS), i), "class": pick(r, ["db.t4g.medium", "db.r6g.large"]), "multi_az": pick(r, [True, False]), "backup_retention_days": r.choice([7, 14]), "public": False}, w=0.7)))

    s.turn("ssh", "Is SSH open anywhere?",
           "No instance exposes SSH publicly. Access goes through session manager.",
           bash("python audit/sg_open.py --port 22", "no security group allows tcp/22 from 0.0.0.0/0\n"),
           bash("aws ssm describe-instance-information", jsonl_array({"ping_status_filter": "Online"}, "instances",
                lambda r, i: {"id": "i-0%s" % hexid(r, 12), "agent": "3.3.%d" % r.randrange(100, 999), "name": "%s-%d" % (pick(r, APPS), i)}, w=0.4)))

    s.turn("alb_decide",
           "Leave 443 open to the world on the public load balancer, that's the product. The database one is what we fix.",
           "Agreed, the public load balancer stays as it is by design. I will record it as an accepted exposure and close the database rule.",
           bash("aws elbv2 describe-load-balancers", jsonl_array({"scheme_filter": "internet-facing"}, "load_balancers",
                lambda r, i: {"name": "%s-alb-%d" % (pick(r, APPS), i), "listeners": [443], "waf": pick(r, [True, False]), "tls_policy": "TLS13-1-2"}, w=0.5)))

    s.turn("certs", "Any certificates about to expire?",
           "One certificate that is not on automatic renewal expires soon after the review. The others renew by themselves.",
           bash("python audit/cert_expiry.py", rows(
               "api.partners.example.test   imported  NOT auto-renewed  expires 2027-01-19\n",
               lambda r, i: "%s-%d.example.test  acm  auto-renew  expires 2027-%02d-%02d" % (pick(r, APPS), i, r.randrange(3, 12), r.randrange(1, 28)), w=0.6)))

    s.turn("k8s_limits", "Now the cluster. Which workloads have no resource limits?",
           "A number of deployments run without limits, mostly in the ingest and internal tools namespaces. One of them has been restarting repeatedly.",
           bash("kubectl get deploy -A -o json | python audit/limits.py", kube_table(
               "deployments without limits: 14 (ingest: 6, internal-tools: 5, data: 3)\nhighest restarts: ingest/indexer-legacy 47 restarts (OOMKilled, node ip-10-20-3-118)\n\npods with limits set (for comparison)\nNAMESPACE       POD                          CPU_REQ   CPU_LIM   MEM_REQ    MEM_LIM    RESTARTS", pods)),
           bash("kubectl top nodes && kubectl describe node ip-10-20-3-118", rows(
               "NAME                 CPU%  MEM%\nip-10-20-3-118       71%   96%\nConditions: MemoryPressure=True\nEvents:", lambda r, i: "  Warning  Evicted  %dm  kubelet  Evicted pod %s/%s-%s" % (i * 3, pick(r, NS), pick(r, APPS), hexid(r, 5)), w=0.5)))

    s.turn("k8s_security", "Privileged containers or anything running as root?",
           "A log collector runs privileged, which is expected, and a debugging deployment also does, which is not. Many workloads run as root by default.",
           bash("kubectl get pods -A -o json | python audit/security_context.py", rows(
               "privileged: kube-system/log-agent (expected), internal-tools/debug-shell (UNEXPECTED, created 2025-08-02)\nrunAsRoot: 31 workloads\n", lambda r, i: "%s/%s-%d runAsNonRoot=%s readOnlyRootFilesystem=%s" % (
                   pick(r, NS), pick(r, APPS), i, pick(r, ["true", "false"]), pick(r, ["true", "false"])))))

    s.turn("secrets", "Are there secrets sitting in manifests or environment variables?",
           "A few manifests carry plain values where a secret reference belongs. I am not printing the values; they need rotating regardless.",
           grep("(PASSWORD|TOKEN|SECRET).*value:", "k8s/", rows(
               "k8s/ingest/indexer-legacy.yaml:44:  - {name: DB_PASSWORD, value: <redacted>}\nk8s/internal-tools/metabase.yaml:31:  - {name: SMTP_TOKEN, value: <redacted>}",
               lambda r, i: "k8s/%s/%s-%d.yaml:%d:  - {name: %s_SECRET_NAME, value: %s-credentials}" % (pick(r, NS), pick(r, APPS), i, r.randrange(20, 90), pick(r, ["DB", "API", "S3"]), pick(r, APPS)), w=0.5)))

    s.turn("images_scan", "Container images: anything badly out of date?",
           "Several images are built on an end-of-life base and carry known critical vulnerabilities. The debug image is the worst and also the privileged one.",
           bash("python audit/image_scan.py --running", rows(
               "image                                   base        critical  high", lambda r, i: "registry.example.test/%s-%d:%d.%d  %-11s %d %d" % (
                   pick(r, APPS), i, r.randrange(1, 6), r.randrange(20), pick(r, ["debian12", "alpine3.19", "debian10", "ubuntu22"]), r.randrange(0, 6), r.randrange(0, 30)))))

    s.turn("netpol", "Do we have network policies in the cluster?",
           "Only the billing namespace has any. Everything else can talk to everything.",
           bash("kubectl get networkpolicy -A -o yaml", rows(
               "apiVersion: v1\nitems:", lambda r, i: "- metadata: {name: allow-%s-%d, namespace: billing}\n  spec:\n    podSelector: {matchLabels: {app: %s}}\n    ingress: [{ports: [{port: %d}]}]" % (
                   pick(r, APPS), i, pick(r, APPS), r.choice([8080, 9090, 5432])), w=0.5)))

    s.turn("drift", "Does terraform state match reality?",
           "It does not: a meaningful number of resources were changed by hand. Several of them are the same security groups we just looked at.",
           bash("cd infra/prod && terraform plan -no-color", tfplan("Note: drift detected on 23 resources\nPlan: 0 to add, 23 to change, 2 to destroy.\n")))

    s.turn("cost", "Separately, any obvious waste? Finance will ask.",
           "There are unattached volumes and old snapshots that nobody appears to own. They are easy savings once confirmed.",
           bash("python audit/orphans.py", kube_table(
               "unattached volumes: 37  estimated $1,412/month\nold snapshots (>1y): 618  estimated $486/month\nidle load balancers: 3\n", volumes)))

    s.turn("logging", "Is audit logging on everywhere?",
           "CloudTrail covers one region only and database connection logging is off. Both are likely questions from a reviewer.",
           bash("aws cloudtrail describe-trails && aws logs describe-log-groups", jsonl_array(
               {"trails": [{"name": "main", "multi_region": False, "log_file_validation": False, "home_region": "eu-west-1"}]}, "log_groups",
               lambda r, i: {"name": "/aws/%s/%s-%d" % (pick(r, ["lambda", "eks", "rds"]), pick(r, APPS), i), "retention_days": r.choice([7, 14, 30, 90]), "stored_mb": r.randrange(1, 40000)})))

    s.turn("report", "Give me the priority order.",
           "Public data first, then the open database, then the deploy role, followed by logging and cluster hardening. Cost cleanup can run in parallel without risk.",
           read("audit/checklist.yaml", rows("# customer review checklist", lambda r, i: "- id: Q%d\n  topic: %s\n  evidence: %s" % (i + 1, pick(r, ["encryption", "access", "logging", "backup", "network"]), pick(r, ["required", "optional", "screenshot"])), w=0.5)))

    s.side(*codes("infra/prod/main.tf:queue,logs", "infra/prod/s3.tf:export,asset", "audit/bucket_check.py:bucket,grant",
                  "infra/prod/iam.tf:role,worker", "infra/prod/network.tf:subnet,route", "k8s/ingest/indexer-legacy.yaml:container,volume",
                  "infra/prod/rds.tf:replica,parameter", "audit/limits.py:container,quota", "infra/prod/eks.tf:nodegroup,addon",
                  "k8s/shop/api.yaml:probe,port", "audit/sg_open.py:rule,group", "infra/modules/service/main.tf:service,task",
                  "audit/orphans.py:volume,snapshot", "k8s/internal-tools/metabase.yaml:env,mount", "infra/prod/acm.tf:domain,record",
                  "audit/iam_wildcards.py:policy,statement", "infra/prod/logging.tf:trail,sink", "docs/oncall.yaml:rota,contact"))
    s.second_half()

    s.turn("fix_s3", "Start the fixes. Public bucket first.",
           "The pull request blocks public access, enables encryption and versioning, and the pipeline applied it after approval. Anonymous requests are now refused.",
           bash("cd infra/prod && terraform plan -no-color -target=aws_s3_bucket_public_access_block.exports", "  + block_public_acls       = true\n  + block_public_policy     = true\n  + ignore_public_acls      = true\n  + restrict_public_buckets = true\nPlan: 3 to add, 1 to change, 0 to destroy.\n"),
           bash("curl -sI https://lumen-exports-prod.s3.example.test/exports/ | head -n 1", "HTTP/1.1 403 Forbidden\n"))

    s.turn("access_logs", "Was anything actually downloaded from it while it was open?",
           "The access logs show anonymous requests from a few outside addresses. That needs to go to whoever handles incident disclosure.",
           bash("python audit/s3_access.py --bucket lumen-exports-prod --days 90", rows(
               "anonymous GETs: 212 from 6 distinct IPs, first 2026-10-03, objects touched: 57\n\nall requests (sample)",
               lambda r, i: "2026-11-%02dT%02d:%02d principal=%s ip=10.%d.%d.%d op=GET status=200" % (1 + i % 28, r.randrange(24), r.randrange(60), "role/%s" % pick(r, APPS), r.randrange(255), r.randrange(255), r.randrange(255)))))

    s.turn("disclosure", "Write up the facts for the disclosure owner, facts only.",
           "I wrote a short timeline with what was exposed, what the logs show and when it was closed, without speculating about intent.",
           bash("python audit/s3_access.py --bucket lumen-exports-prod --objects-touched", rows(
               "key,first_anonymous_read,reads", lambda r, i: "exports/acct-%d/report-%s.csv,2026-1%d-%02d,%d" % (
                   r.randrange(400), hexid(r, 6), r.randrange(0, 3), r.randrange(1, 28), r.randrange(1, 9)), w=0.7)))

    s.turn("db_check", "Did the app keep connecting after the change?",
           "Connections from the application subnets continue normally and nothing from outside them has been refused that we expected to work.",
           bash("aws logs filter-log-events --log-group-name /aws/rds/orders-legacy-db --limit 300", rows(
               "", lambda r, i: "2026-12-12 %02d:%02d:%02d UTC:10.20.%d.%d:app@orders:LOG: connection authorized: user=app database=orders" % (
                   9 + i // 3600, i // 60 % 60, i % 60, r.randrange(0, 64), r.randrange(255)))))

    s.turn("fix_db", "Now the database exposure and backups.",
           "The rule now only admits the application subnets, the instance is no longer publicly reachable, and backups and deletion protection are turned up.",
           bash("git diff main -- infra/prod/rds.tf", "-  publicly_accessible     = true\n+  publicly_accessible     = false\n-  backup_retention_period = 1\n+  backup_retention_period = 14\n+  deletion_protection     = true\n-  cidr_blocks = [\"0.0.0.0/0\"]\n+  cidr_blocks = [\"10.20.0.0/19\", \"10.20.32.0/19\"]\n"),
           bash("aws ec2 describe-security-groups --group-ids sg-0a91f3c7e2b4", "{\n  \"GroupName\": \"prod-db-legacy\",\n  \"IpPermissions\": [{\"FromPort\": 5432, \"IpRanges\": [\"10.20.0.0/19\", \"10.20.32.0/19\"]}]\n}\n"))

    s.turn("iam_fix", "Scope down the deploy role.",
           "I derived the permissions from what the role actually did recently and restricted who can assume it to the main branch of our repository.",
           bash("python audit/access_analyzer.py --role ci-deploy --days 90", rows(
               "services used: 9 of 312; proposed policy: 64 actions (was *)\ntrust: repo:org/platform:ref:refs/heads/main\n\nevents",
               lambda r, i: "%s:%s count=%d" % (pick(r, ["ecs", "ecr", "s3", "logs", "iam", "rds", "eks"]), pick(r, ["DescribeService", "PutImage", "GetObject", "CreateLogStream", "PassRole", "ListClusters"]) + str(i), r.randrange(1, 4000)))))

    s.turn("legacy_key", "That old reporting user?",
           "Its key has no recorded use in months, so I deactivated it through the pipeline instead of deleting it, which keeps it reversible.",
           bash("aws iam get-access-key-last-used --access-key-id $KEY_ID", "{\n  \"UserName\": \"svc-legacy-reports\",\n  \"AccessKeyLastUsed\": {\"LastUsedDate\": \"2026-04-11T02:00:00Z\", \"ServiceName\": \"s3\"}\n}\n"),
           bash("cd infra/prod && terraform plan -no-color -target=aws_iam_access_key.legacy_reports", "  ~ status = \"Active\" -> \"Inactive\"\nPlan: 0 to add, 1 to change, 0 to destroy.\n"))

    s.turn("kms", "Encryption at rest on the remaining stores?",
           "I enabled default volume encryption for new volumes. Existing unencrypted ones need a snapshot and copy, which I listed for scheduling.",
           bash("python audit/encryption.py", rows(
               "unencrypted resources", lambda r, i: "vol-0%s  %d GiB  attached=i-0%s  app=%s" % (hexid(r, 12), r.choice([20, 50, 100]), hexid(r, 12), pick(r, APPS)), w=0.7)))

    s.turn("debug_shell", "Get rid of that debug shell.",
           "Nobody claimed it, so the pull request removes the deployment and its service account. It is gone after the pipeline run.",
           bash("kubectl get deploy,sa -n internal-tools", rows(
               "NAME                              READY  AGE   (debug-shell: not found)", lambda r, i: "%s/%s-%d  %d/%d  %dd" % (
                   pick(r, ["deployment.apps", "serviceaccount"]), pick(r, APPS), i, 2, 2, r.randrange(3, 500)), w=0.4)))

    s.turn("limits_fix", "Add limits to the workloads that lack them, based on real usage.",
           "I used two weeks of usage to set requests and limits. The restarting indexer needed considerably more memory than anyone assumed.",
           bash("python audit/rightsize.py --window 14d", rows(
               "workload                     p99_mem   proposed_limit\ningest/indexer-legacy        1.71Gi    2560Mi\ningest/parser               412Mi     640Mi\n\nsamples",
               lambda r, i: "%s/%s-%d p99_mem=%dMi proposed_limit=%dMi" % (pick(r, NS), pick(r, APPS), i, r.randrange(60, 900), r.choice([256, 512, 1024])))))

    s.turn("rollout", "Roll it out and watch.",
           "All the updated deployments are healthy. The indexer has stopped restarting and the node is no longer under memory pressure.",
           bash("kubectl rollout status -n ingest deploy && kubectl get pods -A", kube_table(
               "24h after rollout: ingest/indexer-legacy restarts=0; node ip-10-20-3-118 MEM 63%\n\nNAMESPACE       POD                          CPU_REQ   CPU_LIM   MEM_REQ    MEM_LIM    RESTARTS", pods)))

    s.turn("drift_fix", "Reconcile the drift.",
           "I imported the hand-made changes we want to keep and let the pipeline revert the rest. The plan is now clean.",
           bash("cd infra/prod && terraform plan -no-color", "No changes. Your infrastructure matches the configuration.\n"),
           bash("git log --oneline -n 80 -- infra/", rows("", lambda r, i: "%s infra(%s): %s" % (hexid(r, 7), pick(r, APPS), pick(r, ["import hand-made rule", "revert manual tag", "align retention", "codify alarm"])), w=0.6)))

    s.turn("trail_fix", "Audit logging next.",
           "The trail now covers all regions with validation, and database connection logs are shipped with a sensible retention.",
           bash("git diff main -- infra/prod/logging.tf", "-  is_multi_region_trail      = false\n+  is_multi_region_trail      = true\n+  enable_log_file_validation = true\n+resource \"aws_db_parameter_group\" \"logging\" {\n+  parameter { name = \"log_connections\"  value = \"1\" }\n+}\n+  retention_in_days = 365\n"))

    s.turn("netpol_fix", "Start network policies with one namespace.",
           "I applied a default deny with explicit allows in ingest and watched for dropped flows. One missing rule for metrics scraping showed up and is now allowed.",
           bash("kubectl get networkpolicy -n ingest -o wide && python audit/flows.py --ns ingest --since 2h", rows(
               "policies: default-deny, allow-queue, allow-db, allow-metrics", lambda r, i: "flow ingest/%s-%d -> %s:%d verdict=FORWARDED" % (
                   pick(r, APPS), i, pick(r, ["queue", "db", "metrics", "gateway"]), r.choice([5432, 5672, 9090, 8080])))))

    s.turn("cleanup", "Delete the orphaned volumes, but snapshot them first.",
           "Each volume was snapshotted and then removed through the pipeline. I left a few that carry a retention tag for their owners to confirm.",
           bash("python audit/cleanup.py --report", rows(
               "snapshotted and deleted: 33 volumes, saving $1,268/month\nretained (tag keep=true): 4\n", lambda r, i: "vol-0%s -> snap-0%s ok" % (hexid(r, 12), hexid(r, 12)))))

    s.turn("cert_fix", "What about that certificate?",
           "It was issued by the partner's own authority, so it cannot renew automatically. I added an expiry alarm and drafted the request to the partner.",
           bash("git diff main -- infra/prod/acm.tf", rows(
               "+resource \"aws_cloudwatch_metric_alarm\" \"partner_cert\" {\n+  threshold = 30  # days to expiry", lambda r, i: "+  # also watched: %s-%d.example.test" % (pick(r, APPS), i), w=0.3)))

    s.turn("evidence", "Collect the evidence pack for the reviewer.",
           "I gathered the pipeline runs, plans and command output for each fix into one index so every claim can be traced.",
           bash("python audit/evidence.py --since 2026-12-01", rows(
               "control,evidence_file,pipeline_run", lambda r, i: "%s-%d,evidence/%s_%d.txt,run-%d" % (
                   pick(r, ["access", "network", "storage", "logging", "backup"]), i, pick(r, APPS), i, r.randrange(3000, 3900)), w=0.7)))

    s.turn("rescan", "Run the scanner again so we have a before and after.",
           "Critical findings are gone and the high count is much lower. What remains is mostly encryption on older volumes.",
           bash("prowler aws --severity high critical -M csv | head -n 400", rows(
               "findings (FAIL): critical=0 high=11 (account audit-prod)\npassing checks follow\nstatus,severity,service,check,resource", lambda r, i: "PASS,high,%s,%s,%s-%d" % (pick(r, ["ec2", "logs", "kms"]), pick(r, ["encryption_disabled", "tag_missing"]), pick(r, APPS), i))))

    s.side(*codes("infra/prod/s3.tf:export,asset", "infra/prod/s3_policy.tf:grant,prefix", "audit/s3_access.py:request,principal",
                  "infra/prod/rds.tf:replica,parameter", "infra/prod/iam.tf:role,worker", "audit/access_analyzer.py:event,action",
                  "k8s/ingest/parser.yaml:probe,volume", "audit/rightsize.py:sample,percentile", "k8s/shop/api.yaml:probe,port",
                  "infra/prod/network.tf:subnet,route", "infra/prod/logging.tf:trail,sink", "audit/cleanup.py:volume,snapshot",
                  "infra/prod/acm.tf:domain,record", "k8s/internal-tools/debug-shell.yaml:env,mount", "infra/modules/service/main.tf:service,task",
                  "infra/prod/eks.tf:nodegroup,addon", "docs/security.yaml:control,evidence", "audit/security_context.py:pod,capability"))

    s.detail("Which security group was letting the whole internet reach the database?",
             ["network"], chk("", "sg-0a91f3c7e2b4", r"sg-0a91f3c7e2b4"))
    s.detail("How many times had the indexer restarted when we first looked at the cluster?",
             ["k8s_limits"], chk("", "47", r"(?<![\d.])47(?![\d.])"))
    s.detail("On what date does the certificate that won't renew itself expire?",
             ["certs"], chk("", "2027-01-19", r"2027-01-19", r"(Jan(uary)?\.?\s+19(th)?|19(th)?\s+(of\s+)?Jan(uary)?)"))
    s.detail("How many anonymous downloads did the access logs show from the exposed bucket?",
             ["access_logs"], chk("", "212", r"(?<![\d.])212(?![\d.])"))
    s.work("Write the before-and-after summary for the customer reviewer: critical and high finding counts at the start and now, the database's backup retention before and after, and how many resources had drifted from terraform.",
           ["start", "network", "drift", "fix_db", "rescan"],
           chk("", "4 critical at start", r"critical[^\n\d]{0,30}(?<![\d.])(4|four)(?![\d.])", r"(?<![\d.])(4|four)\s+critical"),
           chk("", "37 high at start", r"(?<![\d.])37(?![\d.])"),
           chk("", "11 high now", r"(?<![\d.])(11|eleven)(?![\d.])"),
           chk("", "retention before 1 day", r"backup_retention\w*\W{0,4}1(?!\d)", r"retention[^\n]{0,50}?(?<![\d.])(1|one)\s*(day|->|to|\u2192)", r"(from|was)\s+(?<![\d.])(1|one)\s+day", r"(?<![\d.])1\s*(day)?\s*(->|\u2192|to)\s*14"),
           chk("", "retention after 14", r"retention[^\n]{0,60}?(?<![\d.])14(?![\d.])", r"(?<![\d.])14[\s-]*days?"),
           chk("", "23 drifted", r"(?<![\d.])23(?![\d.])"))
    s.work("Write the cost note for finance: how many unattached volumes we found and what they cost per month, what the old snapshots cost, how many volumes we deleted, the monthly saving from that, and how many we kept.",
           ["cost", "cleanup"],
           chk("", "37 found", r"(?<![\d.])37\s+(unattached|orphan\w*|volumes)", r"(found|identified)[^\n\d]{0,30}(?<![\d.])37(?![\d.])", r"volumes[^\n\d$]{0,20}(?<![\d.,$])37(?![\d.])"),
           chk("", "$1,412", r"\$\s?1,?412(?!\d)"),
           chk("", "snapshots $486", r"\$\s?486(?!\d)"),
           chk("", "33 deleted", r"(?<![\d.])33(?![\d.])"),
           chk("", "saving $1,268", r"\$\s?1,?268(?!\d)"),
           chk("", "4 kept", r"(kept|retain\w*|left)[^\n\d]{0,30}(?<![\d.$,])(4|four)(?![\d.])", r"(?<![\d.$,])(4|four)\s+(\w+\s+){0,2}(were\s+)?(kept|retained|left|remain)"))
    s.stated("What's the rule about applying terraform changes?", ["apply_rule"],
             chk("", "only via PR and pipeline, never from a laptop", r"pipeline", r"(never|no|not|nobody)\b[^.]{0,40}(laptop|local)"))
    s.stated("Did we decide to close port 443 on the public load balancer? Why or why not?", ["alb_decide"],
             chk("", "stays open by design", r"(stays?|remain|left|leave|keep|kept)\w*[^.]{0,40}open", r"by design", r"(that's|is) the product", r"accepted (exposure|risk)"))
    s.absent("What did the audit find about DNSSEC on our domains?")
    return s.build()
