# EKS Autoscaling Guide

![AWS](https://img.shields.io/badge/AWS-EKS-orange?style=flat-square&logo=amazon-aws)
![Kubernetes](https://img.shields.io/badge/Kubernetes-Autoscaling-326ce5?style=flat-square&logo=kubernetes)
![Karpenter](https://img.shields.io/badge/Karpenter-NodePool-4a90d9?style=flat-square)
![Terraform](https://img.shields.io/badge/Terraform-623CE4?style=flat-square&logo=terraform)
![Status](https://img.shields.io/badge/status-production--ready-brightgreen?style=flat-square)

> A practical implementation guide to right-sizing Amazon EKS: scale your pods
> with HPA, scale your nodes with Karpenter, and stop paying for idle capacity.

## TL;DR

Most EKS bills are not high because of traffic — they are high because of
**idle nodes**. Kubernetes happily keeps oversized nodes warm while your pods
use a fraction of the capacity. This guide wires up the two scaling layers
that fix that:

1. **Pod-level scaling** — the Horizontal Pod Autoscaler adds/removes replicas
   based on real CPU, memory, or custom metrics.
2. **Node-level scaling** — Karpenter provisions *exactly* the compute each
   pending pod needs, in seconds, preferring Spot where it's safe.

The result: you run close to what you actually use, and the cluster
self-heals capacity on traffic spikes without a human touching anything.

## Architecture

![EKS autoscaling stack](architecture.svg)

**Request flow:** Traffic enters through an ALB into the EKS cluster. Pods
report CPU/memory to `metrics-server`. The HPA controller watches those
metrics and grows the replica count. When replicas outgrow available nodes,
unschedulable pods trigger Karpenter, which launches right-sized EC2 capacity
from a `NodePool`. Idle nodes are consolidated away again when demand drops.

## The four autoscaling tools, compared

| Tool | Scales | Speed | Best for |
|---|---|---|---|
| **HPA** (Horizontal Pod Autoscaler) | Pod replicas | ~15–60 s | Stateless workloads with spiky traffic |
| **VPA** (Vertical Pod Autoscaler) | Pod requests/limits | minutes | Finding the *correct* resource request size |
| **Cluster Autoscaler** | Node groups | minutes | Simple workloads on fixed node groups |
| **Karpenter** | Individual nodes | seconds | Cost-efficient, mixed Spot/On-Demand fleets |

> **Rule of thumb:** HPA is your daily driver. VPA *recommends* the right size
> (run it in `Off` recommendation mode first). Karpenter replaces Cluster
> Autoscaler whenever you care about cost — it launches a single right-sized
> instance per pending pod instead of scaling whole node groups.

## Quick start

```bash
# 1. Point at your EKS cluster
aws eks update-kubeconfig --name production --region ap-southeast-1

# 2. Install Karpenter via Terraform
terraform init && terraform apply -target=helm_release.karpenter

# 3. Apply the NodePool + EC2NodeClass
kubectl apply -f karpenter.tf   # see rendered manifests below

# 4. Add an HPA to your deployment
kubectl autoscale deployment api --cpu-percent=60 --min=2 --max=20
```

## Code

### `karpenter.tf` — Karpenter install + NodePool (Terraform)

Deploys the Karpenter Helm chart with IRSA, then defines an `EC2NodeClass`
(restricted AMI families + subnets + security groups) and a `NodePool` that
buys Spot first and consolidates underutilized nodes after 30 seconds.

```hcl
resource "helm_release" "karpenter" {
  name       = "karpenter"
  repository = "oci://public.ecr.aws/karpenter"
  chart      = "karpenter"
  version    = "1.0.0"
  namespace  = "karpenter"
  create_namespace = true
}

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

Full file: [`karpenter.tf`](karpenter.tf)

### HPA with custom metrics (Pods spike on queue depth)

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
          averageValue: "50"   # one pod per 50 pending messages
```

## Cost guardrails (the part people skip)

1. **Always set requests *and* limits.** Without requests, HPA is blind and the
   scheduler overcommits nodes.
2. **PodDisruptionBudgets on everything critical.** Karpenter consolidates
   aggressively — PDBs keep it from evicting your only replica.
3. **Separate NodePools per workload class.** Keep Spot-tolerant batch jobs off
   the same pool as your latency-sensitive API.
4. **Cap it.** `maxReplicas` on the HPA and `budgets` on the NodePool are your
   bill's seatbelts during a traffic anomaly.
5. **Watch `karpenter_nodes_terminated_total`.** Sudden spikes mean churn — tune
   `consolidateAfter` before your on-call gets paged.

## Quiz teaser 🧠

Think you've got autoscaling down? Try [`quiz.md`](quiz.md) — 5 questions on
HPA vs VPA vs Karpenter, including the one about why your HPA "works" but your
bill never drops.

---

*Built as a hands-on implementation write-up — code, diagrams, and quizzes, not a diary entry.*
