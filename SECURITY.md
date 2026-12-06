# Security policy

## Reporting a vulnerability

Report vulnerabilities privately through GitHub: open the repository's **Security** tab and choose **Report a vulnerability**. Do not open a public issue for a security problem.

Include what you found, how to reproduce it, and the impact you expect. You should get an acknowledgement within seven days.

## Scope

In scope: the gateway code in `src/llm_gateway`, the default guard patterns, the example configuration, and the container build in `Dockerfile`. Examples are authentication bypass, guard bypass on supported fields, budget accounting errors, and leaking client keys or upstream keys into logs or responses.

Out of scope: vulnerabilities in the upstream model providers a deployment is configured to call. Report those to the provider.

## Supported versions

Only the latest release on the default branch receives fixes.
