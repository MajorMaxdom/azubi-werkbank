# Running Azubi-Werkbank on Kubernetes

## Constraints

- **One replica only** (`strategy: Recreate`). Login rate limits and live update
  notifications are kept in memory; all data lives in files. An update means a
  few seconds of downtime.
- One persistent volume holds everything worth keeping. Back it up. Prefer block
  storage; `flock` and file watching are unreliable on some network file systems.

## Test on one machine without a registry (k3s)

Kubernetes only needs to get the image from somewhere. On a single node you can
import it directly. On a fresh Debian or Ubuntu VM (about 2 CPUs, 4 GB), as root:

```sh
apt update && apt install -y curl git docker.io openssl
# keep the client addresses (see below); must exist before k3s starts
mkdir -p /etc/rancher/k3s /var/lib/rancher/k3s/server/manifests
cat > /etc/rancher/k3s/config.yaml <<'EOF'
disable:
  - servicelb
EOF

cat > /var/lib/rancher/k3s/server/manifests/traefik-config.yaml <<'EOF'
apiVersion: helm.cattle.io/v1
kind: HelmChartConfig
metadata:
  name: traefik
  namespace: kube-system
spec:
  valuesContent: |-
    service:
      spec:
        externalTrafficPolicy: Local
    ports:
      web:
        hostPort: 80
      websecure:
        hostPort: 443
    updateStrategy:
      type: RollingUpdate
      rollingUpdate:
        maxUnavailable: 1
        maxSurge: 0
EOF

curl -sfL https://get.k3s.io | sh -

git clone https://github.com/MajorMaxdom/azubi-werkbank && cd azubi-werkbank
docker build -t azubi-werkbank:2.5.2 .
docker save azubi-werkbank:2.5.2 | k3s ctr images import -

sed -i 's#newName: .*#newName: azubi-werkbank#' deploy/k8s/kustomization.yaml
sed -i 's/werkbank.example.de/werkbank.test/g' deploy/k8s/config.yaml deploy/k8s/ingress.yaml

openssl req -x509 -newkey rsa:2048 -nodes -days 30 -subj /CN=werkbank.test \
  -addext "subjectAltName=DNS:werkbank.test" -keyout /root/wb.key -out /root/wb.crt
k3s kubectl apply -f deploy/k8s/namespace.yaml
k3s kubectl -n werkbank create secret tls werkbank-tls --cert=/root/wb.crt --key=/root/wb.key
k3s kubectl apply -k deploy/k8s
k3s kubectl -n werkbank rollout status deploy/werkbank
k3s kubectl -n werkbank exec deploy/werkbank -- \
  werkbank user add admin --name "Test Admin" --role coordinator
```

On your own computer add `<IP of the VM> werkbank.test` to `/etc/hosts` and open
the printed invite link. The certificate warning is expected. k3s uses Traefik,
which ignores the nginx annotation in `ingress.yaml`.

### Client addresses

The two files written before k3s is installed keep the real client addresses.
The k3s load balancer would replace them with `10.42.0.1`, and all users would
share one login limit, so it is switched off and Traefik listens on ports 80 and
443 itself. On a k3s that is already installed, add the two files (merge the
`disable` entry into an existing `config.yaml`) and run `systemctl restart k3s`.
To check, enter a wrong password and look at `ip=` in
`k3s kubectl -n werkbank logs deploy/werkbank | grep login_failed`.

If something fails: `k3s kubectl -n werkbank get pods` and
`k3s kubectl -n werkbank logs deploy/werkbank`.

After an update, build and import the new image, set `newTag` and apply again.
With several nodes every node needs the image; use a registry then.

## Install with a registry

```sh
docker build -t registry.example.de/azubi-werkbank:2.5.2 .
docker push registry.example.de/azubi-werkbank:2.5.2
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

The app keeps invite tokens out of its own log. If you switch on access logging
in the ingress controller, its log contains them.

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
