# EKS Autoscaling — How Much Does Reaction Lag Cost?

![AWS](https://img.shields.io/badge/AWS-EKS-orange?style=flat-square&logo=amazon-aws)
![Kubernetes](https://img.shields.io/badge/Kubernetes-HPA-326ce5?style=flat-square&logo=kubernetes)
![Karpenter](https://img.shields.io/badge/Karpenter-NodePool-4a90d9?style=flat-square)
![Type](https://img.shields.io/badge/type-mini--research-blue)
![Code](https://img.shields.io/badge/code-Python%203%20(stdlib%20only)-3776ab)

> **TL;DR** — Autoscaling is a manager who only hires more waiters *after*
> the queue is already long. It works, but the delay is never free. In a
> simulated spike (2,000 → 8,000 req/s for 20 minutes), HPA + Karpenter
> cut "overload" requests by **90%** versus staying at baseline size
> (5,520,000 → **556,600**) while costing **40% less** than running at
> peak size all hour ($0.54 vs $0.90). The single biggest lever was not
> the HPA target — it was **node provisioning speed**: slow nodes
> (Cluster Autoscaler-style, ~240 s) produced **2.5×** more overload
> than Karpenter-style nodes (~60 s), for almost the same bill.

![Architecture](architecture.svg)

---

## 1. The question

Every EKS cluster autoscaling setup makes the same promise: *pay for what
you use, scale when traffic spikes.* But both scaling layers react with a
delay — metrics are stale, pods take time to start, nodes take longer.
So: **how much does that reaction lag actually cost, in requests served
late and in money, and which knob matters most?**

This repo answers with a small, reproducible simulation
([`autoscaling_sim.py`](autoscaling_sim.py), Python stdlib only) plus the
production wiring it models: HPA for pods, Karpenter for nodes
([`karpenter.tf`](karpenter.tf)).

## 2. Background, in plain words

Think of a restaurant. **Pods** are waiters: each can serve so many
tables. **Nodes** are the dining rooms (EC2 instances) the waiters stand
in — you cannot seat a waiter without floor space. Two managers react to
a rush:

1. **HPA (Horizontal Pod Autoscaler)** — the floor manager. It watches how
   busy the waiters are (CPU utilisation) and calls in more waiters when
   they pass a target, say 60% busy. Why not 100%? Because a waiter who
   is 100% busy has zero slack for the next table — and the manager needs
   headroom while new waiters are still putting on their aprons (pod
   startup).
2. **Karpenter** — the landlord. When new waiters have nowhere to stand
   (pods are *Pending*), it rents exactly the right size of extra room,
   fast, preferring cheap Spot capacity where safe — and hands rooms back
   (*consolidation*) when the rush ends. The older **Cluster Autoscaler**
   does the same job by scaling pre-defined node groups, which is slower
   and coarser: it rents whole pre-furnished floors.

The catch is timing. Metrics arrive ~30 s stale, a pod needs ~30 s to
become ready, and a node needs a minute or more. During that window,
requests arrive faster than the running pods can serve them. In this
study those are counted as **overload requests** — a proxy for the
latency spikes and errors users feel during scale-up.

## 3. How it works

```text
traffic ──► ALB ──► pods (HPA scales replicas on CPU / custom metrics)
                      │  metrics-server reports utilisation (stale ~30 s)
                      ▼
                    HPA controller ──► more replicas requested
                      │  pods Pending if no node room
                      ▼
                    Karpenter ──► launches right-sized EC2 nodes (Spot first)
                      │  demand drops
                      ▼
                    consolidation removes idle nodes
```

| Tool | Scales | Speed | Best for |
|---|---|---|---|
| **HPA** | Pod replicas | ~15–60 s | Stateless workloads with spiky traffic |
| **VPA** | Pod requests/limits | minutes | Finding the *correct* request size (start in `Off` mode) |
| **Cluster Autoscaler** | Node groups | minutes | Simple workloads on fixed node groups |
| **Karpenter** | Individual nodes | ~1 min | Cost-efficient, mixed Spot/On-Demand fleets |

Rule of thumb: HPA is the daily driver, VPA *recommends* the right size,
and Karpenter replaces Cluster Autoscaler whenever cost matters — it
launches one right-sized instance per pending pod instead of scaling
whole node groups.

## 4. Method

One-second-step simulation over 60 minutes (`autoscaling_sim.py`):

- **Traffic:** 2,000 req/s baseline, spike to 8,000 req/s from t=10–30 min.
- **Pods:** 200 req/s each at 100% CPU; HPA target utilisation varied
  (50% / 60% / 80%), evaluated every 15 s on 30 s-stale metrics; new pods
  ready after 30 s.
- **Nodes:** 8 pods per node; Karpenter-style provisioning 60 s vs
  Cluster Autoscaler-style 240 s; idle nodes consolidated after 5 min.
- **Cost:** illustrative $0.10/node-hour — relative comparison, not a quote.
- **Baselines:** fixed at peak size (67 pods) and fixed at baseline size.

## 5. Findings

### The HPA target trades money for smoothness — modestly

| HPA target | Overload requests | Peak pods | Node-hours | Cost |
|---|---|---|---|---|
| 50% | 484,000 | 80 | 5.80 | $0.580 |
| 60% | 556,600 | 67 | 5.40 | $0.540 |
| 80% | 653,400 | 50 | 4.00 | $0.400 |

Running "hotter" (80% target) saves ~26% of the bill versus 60% but
serves ~17% more requests late. A lower target buys headroom — it is
insurance, priced in idle capacity.

### Node speed is the big lever

| Node provisioning | Overload requests | Node-hours | Cost |
|---|---|---|---|
| Karpenter-style (~60 s) | 556,600 | 5.40 | $0.540 |
| Cluster Autoscaler-style (~240 s) | 1,384,600 | 5.10 | $0.510 |

Same HPA, same traffic: slow nodes mean pods sit Pending while the queue
grows — **2.5× the overload for a 6% smaller bill**. If users feel your
spikes, look at node provisioning before tuning HPA percentages.

### Autoscaling vs fixed size

| Strategy | Overload requests | Node-hours | Cost |
|---|---|---|---|
| Fixed at peak (67 pods) | 0 | 9.00 | $0.900 |
| **HPA + Karpenter (60%)** | **556,600** | **5.40** | **$0.540** |
| Fixed at baseline | 5,520,000 | 3.00 | $0.300 |

Fixed-at-peak is the only zero-overload option — and the most expensive
way to buy it. Autoscaling captures most of the protection at 60% of
that cost; the remaining overload is the irreducible price of reacting
instead of predicting. (For predictable spikes, scheduled pre-scaling
beats both.)

## 6. Code

### `autoscaling_sim.py` — reproduce the numbers

```bash
python3 autoscaling_sim.py
```

Stdlib only. Change `SPIKE_RPS`, `METRIC_LAG`, or the provisioning times
at the top of the file to model your own cluster.

### `karpenter.tf` — Karpenter install + NodePool (Terraform)

Deploys the Karpenter Helm chart with IRSA, then defines an
`EC2NodeClass` (restricted AMI families, subnets, security groups) and a
`NodePool` that buys Spot first and consolidates underutilised nodes:

```hcl
resource "kubectl_manifest" "nodepool" {
  yaml_body = <<-YAML
    apiVersion: karpenter.sh/v1
    kind: NodePool
    metadata:
      name: default
    spec:
      template:
        spec:
          requirements:
            - key: karpenter.sh/capacity-type
              operator: In
              values: ["spot", "on-demand"]   # Spot first, On-Demand fallback
            - key: node.kubernetes.io/instance-type
              operator: In
              values: ["m7i.large", "m7i.xlarge", "m7g.large"]
      disruption:
        consolidationPolicy: WhenEmptyOrUnderutilized
        consolidateAfter: 30s
        budgets:
          - nodes: "10%"
  YAML
}
```

Full file: [`karpenter.tf`](karpenter.tf). Quick start:

```bash
aws eks update-kubeconfig --name production --region ap-southeast-1
terraform init && terraform apply -target=helm_release.karpenter
kubectl autoscale deployment api --cpu-percent=60 --min=2 --max=20
```

### HPA on a custom metric (scale workers on queue depth)

CPU is the wrong signal for queue workers — a worker can be idle *and*
behind. Scale on pending messages instead (one pod per 50 messages):

```yaml
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: worker-hpa
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: queue-worker
  minReplicas: 2
  maxReplicas: 30
  metrics:
    - type: Pods
      pods:
        metric:
          name: queue_messages_pending
        target:
          type: AverageValue
          averageValue: "50"
```

## 7. Best practices (the part people skip)

1. **Always set requests *and* limits.** Without requests, HPA is blind
   and the scheduler overcommits nodes.
2. **PodDisruptionBudgets on everything critical.** Karpenter
   consolidates aggressively — PDBs stop it evicting your only replica.
3. **Separate NodePools per workload class.** Keep Spot-tolerant batch
   jobs off the pool serving your latency-sensitive API.
4. **Cap it.** `maxReplicas` on the HPA and `budgets` on the NodePool are
   your bill's seatbelts during a traffic anomaly.
5. **Pre-scale predictable spikes.** A cron-scheduled `minReplicas` bump
   before the daily peak removes the lag entirely for known patterns.

## 8. Troubleshooting

| Symptom | Likely cause | Check |
|---|---|---|
| Pods Pending during spike | No node capacity / Karpenter not provisioning | `kubectl describe pod`, Karpenter controller logs, NodePool limits |
| HPA shows `<unknown>` metrics | metrics-server missing or pod requests unset | `kubectl top pods`, requests in the Deployment |
| Bill never drops after spike | Consolidation blocked by PDBs or `do-not-disrupt` | `karpenter_nodes_terminated_total`, PDB `allowedDisruptions` |
| Replicas flap up/down | Target too tight, no stabilisation window | HPA `behavior.scaleDown.stabilizationWindowSeconds` |
| Spot nodes vanish mid-spike | Interruption with no On-Demand fallback pool | Capacity-type requirements, second NodePool |

## 9. Limitations

- The simulation is a deliberately simple model: one traffic shape, linear
  pod capacity, fixed delays, no AZ failures, no Spot interruptions, and
  an illustrative node price. Real clusters add scheduling constraints,
  image-pull time, and noisy neighbours — all of which make lag *worse*,
  so treat the overload counts as a floor, not a forecast.
- "Overload requests" is a proxy: in production those requests queue,
  retry, or time out depending on load-balancer and client settings.
- Provisioning times (60 s vs 240 s) are representative, not guaranteed;
  measure your own with Karpenter/Cluster Autoscaler metrics.

## 10. References

- Kubernetes — Horizontal Pod Autoscaling:
  https://kubernetes.io/docs/tasks/run-application/horizontal-pod-autoscale/
- Karpenter documentation: https://karpenter.sh/docs/
- AWS EKS Best Practices Guide: https://aws.github.io/aws-eks-best-practices/

---

*Mini-research write-up: question, method, measured findings, and the
production code that implements them.*
