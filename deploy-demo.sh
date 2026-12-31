#!/usr/bin/env bash
# Build main in Actions and deploy brokerdemo to azureuser@4.240.115.71:/opt/demotrade.
set -euo pipefail
gh workflow run deploy-demo.yml --repo BharathA1303/demotrade --ref main
echo 'Track the build and deployment at https://github.com/BharathA1303/demotrade/actions'
