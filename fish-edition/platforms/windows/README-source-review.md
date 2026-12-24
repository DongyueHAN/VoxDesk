# Windows development source subset

These 14 source and dependency metadata files come from the Windows Rust voice-engine development track for the 0.8.0-beta.5+win.rust.6 baseline. This is not an installable plugin or a complete build. Newer experimental patches are not included.

The native directory contains the Rust workers and C ABI bridge. Four JavaScript modules cover text handling and protocol logic. SDK headers, libraries, binaries, model weights, dictionaries, recordings, images, configuration, transcripts, build outputs and repository history are not included. Runtime dependencies are acquired separately under their own terms.

One unit test in native/src/numbers.rs references numbers.json. The original data fixture is deliberately omitted; supply a newly authored synthetic fixture before running that test. The native build needs compatible external sherpa-onnx and ONNX Runtime SDKs. The lockfile is dependency metadata, not redistributed dependencies. A complete, tested Windows build is not claimed by this source review.

Upstream identifies the project code as GPL-3.0-only. The original GPL version 3 text is preserved at the repository root. External dependencies retain their respective terms.
