# Running Azubi-Werkbank on Kubernetes

## Constraints

- **One replica only** (`strategy: Recreate`). Login rate limits and live update
  notifications are kept in memory; all data lives in files. An update means a
  few seconds of downtime.
- One persistent volume holds everything worth keeping. Back it up. Prefer block
  storage; `flock` and file watching are unreliable on some network file systems.

## Install

```sh
docker build -t registry.example.de/azubi-werkbank:1.18.0 .
docker push registry.example.de/azubi-werkbank:1.18.0
```

In `deploy/k8s/` adjust the image name (`kustomization.yaml`), host name
(`ingress.yaml`, `config.yaml`) and `trusted_proxies` (`config.yaml`), then:

```sh
kubectl apply -k deploy/k8s
kubectl -n werkbank exec deploy/werkbank -- \
  werkbank user add mmustermann --name "Max Mustermann" --role coordinator
```

The command prints the invite link for the first Ausbildungskoordinator.

`trusted_proxies` must contain the network the ingress controller connects from.
Otherwise every user appears with the same address and 20 failed logins block
everyone for 15 minutes.

## Certificates

The ingress terminates TLS; the app's `tls_cert`/`tls_key` are not used.

- **cert-manager:** enable the annotation in `ingress.yaml`. Let's Encrypt needs
  a publicly reachable host; for internal names use your CA's issuer.
- **Own certificate:**
  `kubectl -n werkbank create secret tls werkbank-tls --cert=fullchain.pem --key=privkey.pem`

## Workbooks

The volume starts empty. Create workbooks in the browser editor, or copy files:

```sh
kubectl -n werkbank cp ./my-workbook.yaml \
  "$(kubectl -n werkbank get pod -l app=werkbank -o name | cut -d/ -f2)":/var/lib/werkbank/workbooks/
```

## Moving from a server install

Copy `users.yaml`, `data/`, `progress/` and `workbooks/` into the volume (same
layout below `/var/lib/werkbank`).

## E-mail password

Store it in a Secret and set it as environment variable
`WERKBANK_SMTP_PASSWORD` on the container.
