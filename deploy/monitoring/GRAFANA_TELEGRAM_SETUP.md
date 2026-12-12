# Grafana Cloud + Telegram Alerting Setup (Free Tier)

Monitor your deployed AI Proctoring service (`ai-proctor-staging` in `us-east-1`) from your phone and receive Telegram alerts with attached graph screenshots — without hosting a Grafana server.

---

## Step 1: Create a Read-Only AWS IAM User for Grafana (2 min)

1. Open the AWS Console → **IAM → Policies → Create policy → JSON**.
2. Paste the contents of [`grafana-cloudwatch-iam-policy.json`](./grafana-cloudwatch-iam-policy.json) and name it `GrafanaCloudWatchReadOnly`.
   - This grants read-only access to CloudWatch metrics and `/ecs/ai-proctor-staging` logs only (no write permissions, no database/Secrets Manager access).
3. Go to **IAM → Users → Create user**:
   - Name: `grafana-cloudwatch-readonly`
   - Select **Attach policies directly** → choose `GrafanaCloudWatchReadOnly`.
4. Open the created user → **Security credentials → Create access key**:
   - Choose **Third-party service** and copy the **Access key ID** and **Secret access key**.

---

## Step 2: Connect AWS CloudWatch in Grafana Cloud (2 min)

1. Sign up for a free account at <https://grafana.com/> and open your Grafana Cloud stack.
2. In the left menu, go to **Connections → Data sources → Add data source → CloudWatch**.
3. Configure:
   - **Authentication Provider:** `Access & secret key`
   - **Access Key ID / Secret Access Key:** paste the keys from Step 1
   - **Default Region:** `us-east-1`
4. Click **Save & test** — verify it reports CloudWatch and Logs access are working.

---

## Step 3: Import the Ready-Made Dashboard (30 sec)

1. In Grafana, go to **Dashboards → New → Import**.
2. Upload [`grafana-cloudwatch-dashboard.json`](./grafana-cloudwatch-dashboard.json).
3. Select your **CloudWatch** data source when prompted and click **Import**.
4. Open the dashboard URL in your phone browser and bookmark it to your home screen. It shows:
   - Running ECS Tasks (`ECS/ContainerInsights`)
   - ECS CPU & Memory Utilization (`AWS/ECS`)
   - API Route Latency (`avg_ms`, `p95_ms`) & 4xx/5xx Counts (parsed from `proctor.access` in `/ecs/ai-proctor-staging`)
   - Live Incoming API Requests & Recent Errors

---

## Step 4: Connect Telegram Alerts with Graph Screenshots (2 min)

### 4A. Create your Telegram Bot & get your Chat ID
1. On Telegram, message **`@BotFather`** and send `/newbot`. Follow the prompts and copy the **Bot API Token**.
2. Open your new bot in Telegram and click **Start** (send any message like `hi`).
3. Open `https://api.telegram.org/bot<YOUR_BOT_TOKEN>/getUpdates` in your browser and copy the numeric `"id"` inside `"chat": {"id": ...}` (your **Chat ID**).

### 4B. Add Telegram in Grafana
1. In Grafana, go to **Alerting → Contact points → Add contact point**.
2. Set **Integration** to `Telegram`, paste your **BOT API Token** and **Chat ID**, and click **Test** (confirm a test message arrives on your phone).
3. Go to **Alerting → Notification policies**, edit the **Default policy**, and choose your Telegram contact point.

### 4C. Add the 3 Recommended Alert Rules (with Graph Images)
When creating each rule under **Alerting → Alert rules → New alert rule**, expand **Configure notifications**, select **Dashboard and panel**, and pick the matching panel from **AI Proctoring Staging (AWS CloudWatch)** so Grafana attaches a graph screenshot to every Telegram alert:

1. **API Down**
   - **Query:** CloudWatch Metrics (`us-east-1`) → Namespace `ECS/ContainerInsights`, Metric `RunningTaskCount`, Statistic `Average`, Dimensions `ClusterName=ai-proctor-staging`, `ServiceName=ai-proctor-staging`
   - **Condition:** `< 1` for **2m**
   - **Panel link:** `Running ECS Tasks`
2. **High ECS CPU**
   - **Query:** CloudWatch Metrics (`us-east-1`) → Namespace `AWS/ECS`, Metric `CPUUtilization`, Statistic `Average`, Dimensions `ClusterName=ai-proctor-staging`, `ServiceName=ai-proctor-staging`
   - **Condition:** `> 80` for **5m**
   - **Panel link:** `ECS CPU Utilization (%)`
3. **API 5xx Error Spike**
   - **Query:** CloudWatch Logs (`us-east-1`), Log Group `/ecs/ai-proctor-staging`:
     ```
     fields @timestamp
     | filter @message like /proctor\.access/
     | parse @message /status=(?<status>\d+)/
     | filter status >= 500
     | stats count() as errors_5xx
     ```
   - **Condition:** `errors_5xx > 3` over last **5m**
   - **Panel link:** `API Route Latency & Errors (Logs Insights)`
