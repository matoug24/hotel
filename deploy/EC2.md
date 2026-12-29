# Start LibyanBooking on EC2

Use a new dedicated server. Leave the old test instance stopped. Keep the Elastic IP allocated throughout.

## 1. Launch in Frankfurt

In [EC2 in eu-central-1](https://eu-central-1.console.aws.amazon.com/ec2/home?region=eu-central-1#Instances:) choose **Launch instance**.

| Setting | Selection |
| --- | --- |
| Name | libyanbooking-prod |
| Image | Canonical Ubuntu Server 24.04 LTS, 64-bit x86 |
| Instance type | t3.small |
| Key pair | Create an RSA key pair named booking-prod, download the .pem and keep it private |
| Network | Public subnet in the default VPC with auto-assign public IPv4 enabled |
| New security group | SSH TCP 22 from My IP only. HTTP TCP 80 and HTTPS TCP 443 from Anywhere IPv4. Keep default outbound access. |
| Storage | 30 GiB gp3, encrypted |

Leave 5432 and 8000 closed. Review costs before launching. Wait for status checks to pass and copy the new temporary public IPv4.

## 2. Connect from Windows

Open PowerShell. Replace TEMP_IP below. If the key is elsewhere, adjust its path.

```powershell
ssh -i "$HOME\Downloads\booking-prod.pem" ubuntu@TEMP_IP
```

Check the host fingerprint against the instance system log in EC2 before accepting it. Run the following **inside Ubuntu**.

```bash
sudo apt-get update && sudo apt-get install -y git
git clone --depth 1 --branch main https://github.com/matoug24/hotel.git
cd hotel && bash deploy/ec2.sh
```

If GitHub requests credentials for a private repository, use your GitHub username and a short-lived fine-grained token restricted to this repository with read-only Contents access at the password prompt. Keep tokens out of commands and files.

Enter the **permanent** Elastic IP from EC2, then type a new owner password twice. Password input is invisible. Save it in a password manager.

The script uses the checked-out commit, excludes old uploads, creates a dedicated service account, installs Python, PostgreSQL and Caddy, generates local secrets and runs all migrations on an empty database. It checks the application and takes a local backup. Caddy stays stopped until cutover.

Wait for **Local health and backup passed**. If setup fails, keep the IP in place. From the same checkout you can retry the same command after correcting an input or dependency issue. It refuses a different commit or a nonempty database during initialization. Never delete a database to resolve a setup error.

## 3. Move the existing IP

In **EC2 → Elastic IPs**, select the existing address. Choose **Actions → Associate Elastic IP address**, choose **Instance**, select **libyanbooking-prod** and its primary private IP, allow reassociation and click **Associate**. Do not release the address. Both domain A records should point to this address.

The temporary SSH connection may drop. Reconnect from PowerShell using the permanent IP. If SSH remembers the previous test server, verify the new host fingerprint in EC2 before removing the old entry with `ssh-keygen -R PERMANENT_IP`.

```powershell
ssh -i "$HOME\Downloads\booking-prod.pem" ubuntu@PERMANENT_IP
```

On Ubuntu start HTTPS and verify both names. Certificate issuance can take a few minutes.

```bash
sudo systemctl enable --now caddy
curl -fsS https://libyanbooking.com/health
curl -fsS https://www.libyanbooking.com/health
```

Expect `{"status":"ok"}` twice. Sign in at [Owner login](https://libyanbooking.com/owner_login) as `owner`. Create a test property and check [the pilot checklist](../PILOT.md). Optional messaging providers need [separate credentials](../RELEASE.md).

## 4. Before real guests

The daily timer runs at 03:15 server time. Backups under `/var/backups/libyanbooking` share the server disk. Arrange encrypted off-server copies, retention, disk monitoring and a restore test. Store a secure independent copy of `/etc/libyanbooking/app.env` including the signing key. Never commit this file or share its contents.

```bash
sudo systemctl status libyanbooking caddy --no-pager
sudo systemctl list-timers libyanbooking-backup.timer
sudo journalctl -u libyanbooking -u caddy -n 50 --no-pager
df -h /
```

The installer is for first setup. Pulling code into ~/hotel does not update the running copy in /srv/libyanbooking. For future releases, back up first and follow the [deployment notes](../DEPLOY.md). Retire the stopped test instance only after checking the new server.

AWS references include [launching an instance](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/EC2_GetStarted.html), [security groups](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/security-group-rules-reference.html) and [Elastic IP association](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/working-with-eips.html).
