// Defaults for skimling's Kubernetes objects. A deployment overrides what it
// needs and passes the result to objects():
//
//   local skimling = import 'github.com/derfred/skimling/deploy/jsonnet/main.libsonnet';
//   skimling.objects(skimling.config)
{
  name: 'skimling',
  namespace: 'skimling',

  // The release this library belongs to. `scripts/release.sh` bumps VERSION,
  // and the release workflow publishes the image under the same tag, so a
  // library pinned at tag vX.Y.Z always deploys image X.Y.Z.
  version: std.stripChars(importstr 'VERSION', ' \n'),
  image: 'ghcr.io/derfred/skimling:' + self.version,

  // The library renders no Ingress: exposing the Service (Ingress, Gateway,
  // auth proxy) is the deployment's job, and so is deciding who may reach
  // it, since skimling checks no credentials. `host` is the public hostname
  // it is exposed under, if any; with the Service's in-cluster names it is
  // the default for MCP_ALLOWED_HOSTS. null: in-cluster names only.
  host: null,

  // Every key of this Secret becomes an env var (see skimling/config.py):
  // MINIFLUX_API_TOKEN. Created by the platform. Optional in the pod: the
  // server starts without it, and its tools and /status say the API key is
  // missing.
  secretName: 'skimling-secrets',

  // Miniflux's address, as MINIFLUX_URL. The default is its Service in the same
  // cluster; the deployment's network policy must allow the connection.
  minifluxUrl: 'http://miniflux.miniflux.svc.cluster.local',

  // Plain, non-secret settings, as env vars, e.g. { FETCH_TIMEOUT: '15' }.
  // They win over keys of the same name in `secretName`.
  env: {},

  resources: {
    requests: { cpu: '20m', memory: '128Mi' },
    // trafilatura parses whole article pages (FETCH_MAX_BYTES, 5 MB).
    limits: { cpu: '1', memory: '512Mi' },
  },
}
