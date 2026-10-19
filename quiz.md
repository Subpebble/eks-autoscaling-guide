# Quiz — EKS Autoscaling

5 questions. Answers are collapsed — try them first.

---

**Q1.** Your HPA is scaling replicas up and down correctly, but the AWS bill
never drops. What is the most likely missing piece?

<details>
<summary>Answer</summary>

**Node-level scaling.** HPA only changes the *replica count*. If the cluster's
nodes are static (or scaled by slow node groups), freed capacity is never
returned to AWS. Karpenter (or Cluster Autoscaler) consolidates underutilized
nodes away — that's what actually shrinks the bill.

</details>

---

**Q2.** HPA, VPA, Cluster Autoscaler, Karpenter — which one changes the number
of *nodes*, and which ones touch *pods*?

<details>
<summary>Answer</summary>

- **Pods:** HPA (replica count) and VPA (requests/limits per pod).
- **Nodes:** Cluster Autoscaler (whole node groups) and Karpenter (individual
  right-sized nodes).

Mixing them up is the #1 conceptual mistake in autoscaling interviews.

</details>

---

**Q3.** Karpenter is about to consolidate (terminate) a half-empty node. What
Kubernetes object protects your single-replica critical service from going
down during that consolidation?

<details>
<summary>Answer</summary>

A **PodDisruptionBudget (PDB)**. Karpenter respects PDBs — it will not evict
pods if doing so would violate the budget. Without a PDB on critical
single-replica workloads, aggressive consolidation can cause brief outages.

</details>

---

**Q4.** In the sample `karpenter.tf`, the NodePool lists `["spot", "on-demand"]`
under `karpenter.sh/capacity-type`. What does Karpenter do with this ordering,
and why is it safe?

<details>
<summary>Answer</summary>

Karpenter **tries Spot first** and falls back to On-Demand when Spot capacity
is unavailable. It's safe because Karpenter (like any scheduler) only puts
pods there if they tolerate interruption — pair this with PDBs and
multi-replica deployments so a Spot reclaim is a reschedule, not an outage.

</details>

---

**Q5.** Your queue worker scales on `queue_messages_pending` (custom metric)
with `averageValue: "50"` and `maxReplicas: 30`. The queue suddenly holds
1,000,000 messages. How many replicas do you get, and why is the `maxReplicas`
cap the real hero here?

<details>
<summary>Answer</summary>

You get **30 replicas** — the HPA wants 20,000 (1,000,000 ÷ 50) but
`maxReplicas` caps it. That cap is the hero because a poison message or a
stuck consumer can make queue depth explode; without the cap, HPA would scale
to thousands of pods, Karpenter would happily provision nodes for them, and
you'd discover it on the invoice.

</details>

---

*Score yourself: 5/5 — you can size a cluster in your sleep. 3–4 — solid, re-read the cost guardrails. Below 3 — start with the README's comparison table again.*
