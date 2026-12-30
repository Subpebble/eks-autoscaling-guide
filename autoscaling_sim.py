#!/usr/bin/env python3
"""
EKS autoscaling lag simulator (stdlib only).

Plain-words idea: a restaurant that adds waiters only after the queue is
already long will always serve some customers late, no matter how good the
manager is. This script measures that trade-off for Kubernetes on EKS:
the Horizontal Pod Autoscaler (HPA) adds pod replicas, Karpenter (or the
older Cluster Autoscaler) adds EC2 nodes underneath them, and both layers
react with a delay. We simulate a traffic spike and count (a) requests
that arrive faster than the running pods can serve them ("overload
requests", a proxy for latency/errors) and (b) node-hours paid for.

Model (1-second steps, 60 minutes):
  * Traffic: 2,000 req/s baseline, spike to 8,000 req/s from t=10 to 30 min.
  * Each pod serves 200 req/s at 100% CPU. HPA targets a CPU utilisation
    (e.g. 60%): desired replicas = demand implied by the metrics /
    (pod capacity x target) -- the demand form of the real HPA ratio
    formula -- evaluated every 15 s on metrics that are 30 s stale.
  * New pods take 30 s to become ready. Pods only run if node capacity
    exists: 8 pods per node. Karpenter provisions a node in ~60 s;
    Cluster Autoscaler-style node groups take ~240 s (illustrative).
  * Idle nodes are consolidated away after a delay (Karpenter
    consolidateAfter), which trades cost against re-provisioning risk.
  * Node price: USD 0.10/hour illustrative (order of a small general
    purpose instance); the point is relative comparison, not a quote.
"""
import math

POD_RPS = 200          # requests/s one pod serves at 100% CPU
PODS_PER_NODE = 8
BASE_RPS, SPIKE_RPS = 2000, 8000
SPIKE_START, SPIKE_END = 600, 1800     # seconds
DURATION = 3600
NODE_USD_PER_HOUR = 0.10
METRIC_LAG = 30        # metrics-server / CloudWatch staleness
POD_STARTUP = 30
HPA_PERIOD = 15


def traffic(t):
    return SPIKE_RPS if SPIKE_START <= t < SPIKE_END else BASE_RPS


def simulate(target=0.60, node_provision_s=60, consolidate_after=300,
             fixed_replicas=None):
    # spec_replicas = what the Deployment asks for (incl. pending pods);
    # running = pods actually serving. The real HPA formula multiplies the
    # *spec* count, which is what stops it re-adding the same pods every
    # 15 s while they are still starting.
    spec = fixed_replicas or math.ceil(BASE_RPS / (POD_RPS * target))
    running = spec
    nodes = math.ceil(spec / PODS_PER_NODE)
    pending_pods = []      # (ready_time, count)
    pending_nodes = []     # ready_time list
    demand_history = []
    overload = 0.0
    node_seconds = 0
    peak_spec = spec
    idle_since = None
    last_hpa = -HPA_PERIOD

    for t in range(DURATION):
        rps = traffic(t)
        capacity = running * POD_RPS
        if rps > capacity:
            overload += rps - capacity
        util = rps / capacity if capacity else 0.0
        demand_history.append(rps)  # demand history; HPA sees it METRIC_LAG late
        node_seconds += nodes
        peak_spec = max(peak_spec, spec)

        ready = sum(c for rt, c in pending_pods if rt <= t)
        pending_pods = [(rt, c) for rt, c in pending_pods if rt > t]
        running += ready
        new_nodes = sum(1 for rt in pending_nodes if rt <= t)
        pending_nodes = [rt for rt in pending_nodes if rt > t]
        nodes += new_nodes

        if fixed_replicas:
            continue

        if t - last_hpa >= HPA_PERIOD:
            last_hpa = t
            stale_rps = demand_history[max(0, t - METRIC_LAG)]
            # Demand implied by stale metrics: stale_util * running capacity.
            # (Equivalent to the HPA ratio formula when spec == running;
            # using implied demand avoids re-adding pods that are already
            # pending, which real HPA also guards against via missing-metric
            # handling and scale-up rate limits.)
            desired = math.ceil(stale_rps / (POD_RPS * target))
            desired = max(2, min(200, desired))
            if desired > spec:
                add = desired - spec
                room = (nodes + len(pending_nodes)) * PODS_PER_NODE - spec
                if add > room:
                    need_nodes = math.ceil((add - room) / PODS_PER_NODE)
                    pending_nodes += [t + node_provision_s] * need_nodes
                    pending_pods.append((t + node_provision_s + POD_STARTUP, add))
                else:
                    pending_pods.append((t + POD_STARTUP, add))
                spec = desired
            elif desired < spec and t > SPIKE_END:
                spec = desired
                running = min(running, desired)

        needed_nodes = math.ceil(spec / PODS_PER_NODE)
        if nodes > needed_nodes:
            if idle_since is None:
                idle_since = t
            elif t - idle_since >= consolidate_after:
                nodes = needed_nodes
                idle_since = None
        else:
            idle_since = None

    return {
        "overload_requests": int(overload),
        "node_hours": node_seconds / 3600,
        "cost_usd": node_seconds / 3600 * NODE_USD_PER_HOUR,
        "peak_replicas": peak_spec,
    }


def main():
    print("EKS autoscaling spike: 2,000 -> 8,000 req/s for 20 min, 1 h window")
    print("pod = 200 req/s @100% CPU, 8 pods/node, metric lag 30 s, pod startup 30 s\n")

    print("HPA target utilisation (Karpenter 60 s nodes)")
    print("-" * 74)
    for target in (0.50, 0.60, 0.80):
        r = simulate(target=target)
        print(f"target {target:.0%}   overload {r['overload_requests']:>9,} req   "
              f"peak pods {r['peak_replicas']:>3}   node-hours {r['node_hours']:.2f}   "
              f"cost ${r['cost_usd']:.3f}")

    print("\nNode provisioning speed (target 60%)")
    print("-" * 74)
    for label, secs in (("Karpenter ~60 s", 60), ("Cluster Autoscaler ~240 s", 240)):
        r = simulate(node_provision_s=secs)
        print(f"{label:<28} overload {r['overload_requests']:>9,} req   "
              f"node-hours {r['node_hours']:.2f}   cost ${r['cost_usd']:.3f}")

    print("\nBaselines")
    print("-" * 74)
    peak = math.ceil(SPIKE_RPS / (POD_RPS * 0.60))
    r = simulate(fixed_replicas=peak)
    print(f"fixed at peak ({peak} pods)      overload {r['overload_requests']:>9,} req   "
          f"node-hours {r['node_hours']:.2f}   cost ${r['cost_usd']:.3f}")
    r = simulate(fixed_replicas=math.ceil(BASE_RPS / (POD_RPS * 0.60)))
    print(f"fixed at baseline              overload {r['overload_requests']:>9,} req   "
          f"node-hours {r['node_hours']:.2f}   cost ${r['cost_usd']:.3f}")


if __name__ == "__main__":
    main()
