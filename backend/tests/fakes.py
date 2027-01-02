"""In-memory stand-ins for the Docker Engine API and GitHub, served through httpx.MockTransport."""

import base64
import json

import httpx

AI_MANIFEST = {
    "schema": 1,
    "id": "ai-platform",
    "name": "AI Platform",
    "description": "Local models.",
    "features": [
        {"id": "folders", "label": "Chat folders"},
        {"id": "images", "label": "Image generation", "default": False},
    ],
    "image": "ghcr.io/amy-workspaice/ai-platform",
    "variants": [
        {"id": "full", "name": "Full", "tag": "latest", "gpu": True},
        {"id": "slim", "name": "Slim", "tag": "slim"},
    ],
    "port": 8484,
    "data": "/data",
    "settings": [{"name": "AMY_HF_TOKEN", "label": "Hugging Face token", "secret": True}],
    "provides": {"ai": {"key_env": "AMY_API_KEY"}},
}

NOTEBOOK_MANIFEST = {
    "schema": 1,
    "id": "notebook",
    "name": "Notebook",
    "image": "ghcr.io/amy-workspaice/notebook",
    "port": 8490,
    "requires": {"ai": {"url_env": "AMY_AI_URL", "key_env": "AMY_AI_KEY"}},
}


class FakeDocker:
    def __init__(self, runtimes: dict | None = None, used_ports: list[int] | None = None):
        self.containers: dict[str, dict] = {}
        self.missing_paths: set[str] = set()
        self.networks: set[str] = set()
        self.volumes_removed: list[str] = []
        self.pulls: list[tuple[str, str, dict | None]] = []
        self.runtimes = runtimes or {"runc": {}}
        self.pull_error: str | None = None
        self.start_error: str | None = None
        self.create_failures = 0
        self.create_conflicts = 0
        self.conflict_state = "exited"
        self.removing = 0
        self.repo_digests: dict[str, list[str]] = {}
        self.dangling: list[dict] = []
        self.images_removed: list[str] = []
        self.foreign = [
            {"Names": ["/other"], "Labels": {}, "State": "running", "Ports": [{"PublicPort": p}]}
            for p in used_ports or []
        ]

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path, method = request.url.path, request.method
        if path == "/info":
            return httpx.Response(200, json={"Runtimes": self.runtimes})
        if path == "/version":
            return httpx.Response(200, json={"Version": "27.0.0"})
        if path == "/images/create":
            auth = request.headers.get("X-Registry-Auth")
            decoded = json.loads(base64.urlsafe_b64decode(auth)) if auth else None
            self.pulls.append((request.url.params["fromImage"], request.url.params["tag"], decoded))
            if self.pull_error:
                return httpx.Response(200, text=json.dumps({"error": self.pull_error}) + "\n")
            lines = [
                {"status": "Downloading", "id": "a", "progressDetail": {"current": 5, "total": 10}},
                {"status": "Pull complete", "id": "a", "progressDetail": {}},
            ]
            return httpx.Response(200, text="\n".join(json.dumps(x) for x in lines) + "\n")
        if path == "/networks":
            return httpx.Response(200, json=[{"Name": n} for n in self.networks])
        if path.startswith("/networks/") and path.endswith("/connect"):
            net = path.split("/")[2]
            cid = json.loads(request.content)["Container"]
            c = self.containers.get(cid)
            if c is None:
                return httpx.Response(404, json={"message": "No such container"})
            c.setdefault("networks", set()).add(net)
            return httpx.Response(200)
        if path == "/networks/create":
            self.networks.add(json.loads(request.content)["Name"])
            return httpx.Response(201, json={"Id": "net"})
        if path == "/containers/json":
            label = None
            if "filters" in request.url.params:
                label = json.loads(request.url.params["filters"])["label"][0]
            out = []
            for name, c in self.containers.items():
                cfg = c["config"]
                binding = cfg["HostConfig"]["PortBindings"]
                ports = [{"PublicPort": int(b[0]["HostPort"])} for b in binding.values()]
                out.append({"Names": [f"/{name}"], "Labels": cfg["Labels"], "State": c["state"],
                            "Status": c["state"].title(), "Ports": ports, "ImageID": f"sha256:{name}"})  # fmt: skip
            if label:
                return httpx.Response(200, json=[c for c in out if label in c["Labels"]])
            return httpx.Response(200, json=out + self.foreign)
        if path == "/containers/create":
            name = request.url.params["name"]
            if self.create_conflicts:
                self.create_conflicts -= 1
                self.containers[name] = {"config": {}, "state": self.conflict_state}
            if name in self.containers:
                return httpx.Response(409, json={"message": "Conflict"})
            config = json.loads(request.content)
            if self.create_failures:
                self.create_failures -= 1
                return httpx.Response(500, json={"message": "create failed"})
            if config["HostConfig"].get("DeviceRequests") and "nvidia" not in self.runtimes:
                return httpx.Response(
                    500,
                    json={
                        "message": 'could not select device driver "" with capabilities: [[gpu]]'
                    },
                )
            for m in config["HostConfig"].get("Mounts") or []:
                if m["Type"] == "bind" and m["Source"] in self.missing_paths:
                    msg = f'invalid mount config for type "bind": bind source path does not exist: {m["Source"]}'
                    return httpx.Response(400, json={"message": msg})
            self.containers[name] = {"config": config, "state": "created"}
            return httpx.Response(201, json={"Id": name})
        parts = path.strip("/").split("/")
        if parts[0] == "containers" and len(parts) >= 2:
            name = parts[1]
            c = self.containers.get(name)
            if method == "DELETE":
                if c is None:
                    return httpx.Response(404, json={"message": "No such container"})
                if self.removing:
                    self.removing -= 1
                    return httpx.Response(409, json={"message": "removal already in progress"})
                del self.containers[name]
                return httpx.Response(204)
            if c is None:
                return httpx.Response(404, json={"message": "No such container"})
            action = parts[2]
            if action == "start" and self.start_error:
                c["error"] = self.start_error
                return httpx.Response(500, json={"message": self.start_error})
            if action in ("start", "restart"):
                c["state"], c["error"] = "running", ""
            elif action == "stop":
                c["state"] = "exited"
            elif action == "logs":
                text = getattr(self, "logs_text", b"hello")
                frame = b"\x01\x00\x00\x00" + len(text).to_bytes(4, "big") + text
                return httpx.Response(200, content=frame)
            elif action == "json":
                state = {"Status": c["state"], "Running": c["state"] == "running",
                         "Error": c.get("error", ""), "ExitCode": 0, "OOMKilled": False}  # fmt: skip
                nets = {n: {} for n in c.get("networks", ())}
                return httpx.Response(200, json={"Id": name, "Name": f"/{name}", "State": state,
                                                 "Config": {"Env": c["config"].get("Env", [])},
                                                 "NetworkSettings": {"Networks": nets}})  # fmt: skip
            elif action == "archive":
                import io
                import tarfile

                content = (c.get("files") or {}).get(request.url.params["path"])
                if content is None:
                    return httpx.Response(404, json={"message": "Could not find the file"})
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w") as tar:
                    info = tarfile.TarInfo("root.crt")
                    info.size = len(content)
                    tar.addfile(info, io.BytesIO(content))
                return httpx.Response(200, content=buf.getvalue())
            return httpx.Response(204)
        if path == "/images/json":
            return httpx.Response(200, json=self.dangling)
        if parts[0] == "images" and method == "DELETE":
            image_id = "/".join(parts[1:])
            self.dangling = [i for i in self.dangling if i["Id"] != image_id]
            self.images_removed.append(image_id)
            return httpx.Response(200, json=[{"Deleted": image_id}])
        if parts[0] == "images" and len(parts) == 3 and parts[2] == "json":
            image_id = parts[1]
            name = image_id.removeprefix("sha256:")
            default = (
                [f"{self.containers[name]['config']['Image'].rsplit(':', 1)[0]}@sha256:old"]
                if name in self.containers
                else []
            )
            return httpx.Response(
                200, json={"Id": image_id, "RepoDigests": self.repo_digests.get(image_id, default)}
            )
        if parts[0] == "volumes" and method == "DELETE":
            self.volumes_removed.append(parts[1])
            return httpx.Response(204)
        return httpx.Response(404, json={"message": f"unhandled {method} {path}"})


class FakeGitHub:
    """Public repos are always listed; private ones only with the right token."""

    TOKEN = "ghp_valid_token_123"

    def __init__(self):
        self.others: dict = {}
        self.repos = [
            {"full_name": "Amy-WorkspAIce/ai-platform", "private": False, "topics": ["amy-workspaice-app"],
             "default_branch": "main", "html_url": "https://github.com/Amy-WorkspAIce/ai-platform"},
            {"full_name": "Amy-WorkspAIce/notebook", "private": True, "topics": ["amy-workspaice-app"],
             "default_branch": "main", "html_url": "https://github.com/Amy-WorkspAIce/notebook"},
            {"full_name": "Amy-WorkspAIce/brand", "private": False, "topics": [], "default_branch": "main"},
        ]  # fmt: skip
        self.manifests = {
            "Amy-WorkspAIce/ai-platform": AI_MANIFEST,
            "Amy-WorkspAIce/notebook": NOTEBOOK_MANIFEST,
        }
        self.down = False
        self.ai_platforms: dict[str, str] = {}
        self.registry: dict[str, str] = {}
        self.connector_calls: list[tuple[str, str, dict | None, str | None]] = []
        self.connectors: set[str] = set()
        self.ai_down = False
        self.service_calls: list[tuple[str, str, str, dict | None, str | None]] = []
        self.health_versions: dict[str, str] = {}
        self.backups: dict[str, bytes] = {}
        self.restores: list[tuple[str, bytes, str | None]] = []
        self.exports: dict[str, bytes] = {}
        self.old_apps: set[str] = set()
        self.account_events: list[tuple[str, str]] = []
        self.git = FakeGit("alex/amy-copy")

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        if host in self.others:
            return self.others[host](request)
        if host == "ghcr.io":
            if path == "/token":
                return httpx.Response(200, json={"token": "registry-token"})
            repo, _, tag = path.removeprefix("/v2/").partition("/manifests/")
            digest = self.registry.get(f"{repo}:{tag}")
            return (
                httpx.Response(200, headers={"docker-content-digest": digest})
                if digest
                else httpx.Response(404)
            )
        if host == "ai-platform" and path.startswith("/api/connectors/"):
            if self.ai_down:
                raise httpx.ConnectError("starting")
            body = json.loads(request.content) if request.content else None
            auth = request.headers.get("Authorization")
            app_id = path.rsplit("/", 1)[1]
            self.connector_calls.append((request.method, app_id, body, auth))
            if request.method == "DELETE":
                self.connectors.discard(app_id)
                return httpx.Response(204)
            created = app_id not in self.connectors
            self.connectors.add(app_id)
            return httpx.Response(200, json={**(body or {}), "created": created})
        if path.startswith("/api/auth/hub/") and path.rsplit("/", 1)[1] in (
            "account-deleted",
            "account-changed",
            "account-renamed",
            "devices",
        ):
            self.account_events.append((host, json.loads(request.content)["token"]))
            return httpx.Response(200, json={"ok": True})
        if "/api/service-keys/hub/" in path and host != "api.github.com":
            body = json.loads(request.content) if request.content else None
            auth = request.headers.get("Authorization")
            self.service_calls.append((request.method, host, path.rsplit("/", 1)[1], body, auth))
            if request.method == "DELETE":
                return httpx.Response(204)
            return httpx.Response(200, json={"ok": True, "notes": []})
        if path in ("/api/backup", "/api/export") and host in self.old_apps:
            return httpx.Response(404, json={"detail": "Not Found"})
        if path == "/api/backup" and host in self.backups:
            return httpx.Response(200, content=self.backups[host])
        if path == "/api/backup/restore" and host in self.backups:
            self.restores.append((host, request.read(), request.headers.get("Authorization")))
            return httpx.Response(200, json={"staged": True, "backup": {"app": host}})
        if path == "/api/export" and host in self.exports:
            return httpx.Response(200, content=self.exports[host])
        if host in self.health_versions and path == "/health":
            return httpx.Response(200, json={"status": "ok", "version": self.health_versions[host]})
        if host != "api.github.com":
            base = f"{request.url.scheme}://{request.url.netloc.decode()}"
            if path == "/v1/models" and base in self.ai_platforms:
                ok = request.headers.get("Authorization") == f"Bearer {self.ai_platforms[base]}"
                return httpx.Response(200 if ok else 401, json={"data": []})
            raise httpx.ConnectError("unreachable")
        if self.down:
            raise httpx.ConnectError("github down")
        authed = request.headers.get("Authorization") == f"Bearer {self.TOKEN}"
        if request.headers.get("Authorization") and not authed:
            return httpx.Response(401, json={"message": "Bad credentials"})
        if path.startswith(f"/repos/{self.git.full}"):
            if not authed:
                return httpx.Response(404, json={"message": "Not Found"})
            return self.git.handle(request, path.removeprefix(f"/repos/{self.git.full}"))
        if path == "/user":
            return httpx.Response(
                200, json={"login": "alex"}, headers={"x-oauth-scopes": "repo, read:packages"}
            )
        if path == "/orgs/Amy-WorkspAIce/repos":
            return httpx.Response(200, json=[r for r in self.repos if authed or not r["private"]])
        if path.endswith("/contents/amy-app.json"):
            full = path.removeprefix("/repos/").removesuffix("/contents/amy-app.json")
            repo = next((r for r in self.repos if r["full_name"] == full), None)
            if repo is None or (repo["private"] and not authed) or full not in self.manifests:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json=self.manifests[full])
        return httpx.Response(404, json={"message": "Not Found"})


class FakeGit:
    """Just enough of GitHub's repo + Git Data API for Copy to GitHub."""

    def __init__(self, full: str):
        self.full = full
        self.private = True
        self.blobs: dict[str, bytes] = {}
        self.trees: dict[str, dict[str, str]] = {}
        self.commits: dict[str, dict] = {}
        self.head: str | None = None
        self.blob_uploads = 0

    def files(self) -> dict[str, bytes]:
        if self.head is None:
            return {}
        tree = self.trees[self.commits[self.head]["tree"]]
        return {p: self.blobs[s] for p, s in tree.items()}

    @staticmethod
    def _sha(text: str) -> str:
        import hashlib

        return hashlib.sha1(text.encode()).hexdigest()  # noqa: S324

    def _tree(self, entries: dict[str, str]) -> str:
        sha = self._sha(json.dumps(sorted(entries.items())))
        self.trees[sha] = entries
        return sha

    def _commit(self, tree: str, parents: list[str], message: str) -> str:
        sha = self._sha(f"{tree}{parents}{message}{len(self.commits)}")
        self.commits[sha] = {"tree": tree, "parents": parents, "message": message}
        return sha

    def handle(self, request: httpx.Request, path: str) -> httpx.Response:
        import base64

        from app.github_copy import git_sha

        m, body = request.method, json.loads(request.content) if request.content else {}
        if path == "" and m == "GET":
            return httpx.Response(200, json={"private": self.private, "default_branch": "main"})
        if path == "/git/ref/heads/main":
            if self.head is None:
                return httpx.Response(409, json={"message": "Git Repository is empty."})
            return httpx.Response(200, json={"object": {"sha": self.head}})
        if path == "/contents/README.md" and m == "PUT":
            data = base64.b64decode(body["content"])
            self.blobs[git_sha(data)] = data
            self.head = self._commit(self._tree({"README.md": git_sha(data)}), [], body["message"])
            return httpx.Response(201, json={})
        if path.startswith("/git/commits/") and m == "GET":
            c = self.commits[path.rsplit("/", 1)[1]]
            return httpx.Response(200, json={"tree": {"sha": c["tree"]}})
        if path.startswith("/git/trees/") and m == "GET":
            sha = path.rsplit("/", 1)[1].split("?")[0]
            tree = [{"path": p, "type": "blob", "sha": s} for p, s in self.trees[sha].items()]
            return httpx.Response(200, json={"tree": tree})
        if path == "/git/blobs" and m == "POST":
            data = base64.b64decode(body["content"])
            self.blobs[git_sha(data)] = data
            self.blob_uploads += 1
            return httpx.Response(201, json={"sha": git_sha(data)})
        if path == "/git/trees" and m == "POST":
            entries = {e["path"]: e["sha"] for e in body["tree"]}
            assert all(s in self.blobs for s in entries.values())
            return httpx.Response(201, json={"sha": self._tree(entries)})
        if path == "/git/commits" and m == "POST":
            sha = self._commit(body["tree"], body["parents"], body["message"])
            return httpx.Response(201, json={"sha": sha})
        if path == "/git/refs/heads/main" and m == "PATCH":
            self.head = body["sha"]
            return httpx.Response(200, json={})
        return httpx.Response(404, json={"message": "Not Found"})
