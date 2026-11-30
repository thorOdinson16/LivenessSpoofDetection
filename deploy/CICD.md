# CI/CD

The pipeline is [`.github/workflows/ci-cd.yml`](../.github/workflows/ci-cd.yml).

| Job | Runs on | What it does |
|---|---|---|
| Backend tests | pull requests, pushes to `main`, manual | `pytest` on Python 3.10 with CPU packages. The smoke test is left out (it needs a face photo). |
| Frontend build | same | `npm ci` and `npm run build`; keeps `frontend/dist` for the deploy job |
| Deploy to AWS | pushes to `main` and manual runs on `main`, after both jobs pass | `deploy_aws.py update --code-only`, then checks `/health` |

CI needs no setup and no AWS. Deployment to AWS is optional: the job is **skipped** until `AWS_DEPLOY_ROLE_ARN` is
set.

## Turning on deployment

CD updates a server that already exists. It never creates or removes AWS resources.

1. From your own machine, create the server once: build the frontend, then `python deploy/deploy_aws.py up`.
2. In AWS IAM, add the identity provider `https://token.actions.githubusercontent.com` with audience
   `sts.amazonaws.com`.
3. Create a role for GitHub with the two policies below. Replace `ACCOUNT_ID`, `REGION`, `BUCKET` and `INSTANCE_ID`
   (the last two are in `deploy/state.json`).

   Trust policy (only this repository's `production` environment can assume the role):

   ```json
   {"Version": "2012-10-17", "Statement": [{
     "Effect": "Allow",
     "Principal": {"Federated": "arn:aws:iam::ACCOUNT_ID:oidc-provider/token.actions.githubusercontent.com"},
     "Action": "sts:AssumeRoleWithWebIdentity",
     "Condition": {"StringEquals": {
       "token.actions.githubusercontent.com:aud": "sts.amazonaws.com",
       "token.actions.githubusercontent.com:sub": "repo:thorOdinson16/LivenessSpoofDetection:environment:production"}}}]}
   ```

   Permissions policy:

   ```json
   {"Version": "2012-10-17", "Statement": [
     {"Effect": "Allow", "Action": "s3:PutObject", "Resource": "arn:aws:s3:::BUCKET/bundle.tar.gz"},
     {"Effect": "Allow", "Action": "ssm:SendCommand", "Resource": [
       "arn:aws:ec2:REGION:ACCOUNT_ID:instance/INSTANCE_ID",
       "arn:aws:ssm:REGION::document/AWS-RunShellScript"]},
     {"Effect": "Allow", "Action": "ssm:GetCommandInvocation", "Resource": "*"}]}
   ```

4. In GitHub, under **Settings > Secrets and variables > Actions > Variables**, add these repository variables:

   | Variable | Value |
   |---|---|
   | `AWS_DEPLOY_ROLE_ARN` | ARN of the role from step 3 |
   | `DEPLOY_STATE` | the full contents of `deploy/state.json` |
   | `AWS_REGION` | the server's region (optional, default `us-east-1`) |

5. Under **Settings > Environments**, create `production`. Limit it to the `main` branch, and add yourself as a required
   reviewer if each deploy should wait for approval (availability depends on the repository's visibility and plan).

## Things to know
- The deploy role can run shell commands as root on that one instance, so anyone who can push to `main` can reach the
  server and its secrets. Protect the branch.
- Secrets stay in SSM Parameter Store. After changing a secret or the instance's IAM policy, run
  `python deploy/deploy_aws.py update` from your own machine.
- After `down` and a new `up`, update `DEPLOY_STATE` and the instance ID in the role's policy.
- Temporary workshop accounts may not allow creating an identity provider or role. CI still works; deploy by hand.
- Model weights are downloaded during deploy and checked against [`models.sha256`](models.sha256). Update that file when
  you change a model.
