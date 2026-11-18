# Maven delivery smoke test

Run the end-to-end fixture from the repository root with Bazelisk, uv and a JDK providing `javadoc` on PATH.

```sh
uv run --locked --project experiments/05-trust-and-freshness python integrations/smoke.py
```

The test builds `org.example:greeting:1.0` and its index using Bazel, packages the API documentation, and starts a loopback HTTP server over a temporary Maven-layout repository. The fixture client uses plain HTTP. It can fetch the primary JAR on its own, check selected classifier paths with `HEAD`, and fetch each available classifier with `GET`. The test records the request trace, including a missing classifier that becomes available after the first fetch.

| Maven artifact | Role |
| --- | --- |
| `greeting-1.0.jar` | Compiled release, identified by SHA-256 |
| `greeting-1.0-sources.jar` | Optional sources |
| `greeting-1.0-javadoc.jar` | Optional rendered documentation |
| `greeting-1.0-rote-index.jar` | Whole-release Rote facts and compiler ABI |

All four artifacts share the repository path `org/example/greeting/1.0/`. The fixture publishes each classifier independently and checks that only the requested bytes cross the network. Once the server stops, the test queries a declaration and its documentation from downloaded bytes and compiles the consumer's own Java source against the published ABI. See the [JVM reader and CLI](../jvm/README.md).

## Acceptance

Experiment 05 supplies the local operator, signing keys, witnessed log, signed discovery and status records, and persisted client state. The campaign binds the binary hash to the index hash for `pkg:maven/org.example/greeting@1.0`. The client checks both downloaded digests and current status before use. The test also checks refusal of substituted bytes and verifies that withdrawal persists across a client restart. This fixture models a trusted local campaign with a simulated clock.
