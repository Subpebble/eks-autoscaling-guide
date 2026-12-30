# karpenter.tf — install Karpenter on EKS and define a cost-aware NodePool.
# Companion to: eks-autoscaling-guide (README.md, architecture.svg, autoscaling_sim.py)
#
# Assumes: an existing EKS cluster + VPC module outputs.
# Providers needed: aws, helm, kubectl.

terraform {
  required_providers {
    aws     = { source = "hashicorp/aws", version = "~> 5.0" }
    helm    = { source = "hashicorp/helm", version = "~> 2.13" }
    kubectl = { source = "gavinbunney/kubectl", version = "~> 1.14" }
  }
}

variable "cluster_name" {
  description = "Name of the EKS cluster"
  type        = string
  default     = "production"
}

variable "region" {
  description = "AWS region"
  type        = string
  default     = "ap-southeast-1"
}

# ---------------------------------------------------------------------------
# 1. IRSA role so Karpenter can launch / terminate EC2 on your behalf
# ---------------------------------------------------------------------------
module "karpenter_irsa" {
  source  = "terraform-aws-modules/iam/aws//modules/iam-role-for-service-accounts-eks"
  version = "~> 5.39"

  role_name = "karpenter-controller-${var.cluster_name}"

  role_policy_arns = {
    karpenter = aws_iam_policy.karpenter_controller.arn
  }

  oidc_providers = {
    main = {
      provider_arn               = "arn:aws:iam::${data.aws_caller_identity.current.account_id}:oidc-provider/${replace(data.aws_eks_cluster.main.identity[0].oidc[0].issuer, "https://", "")}"
      namespace_service_accounts = ["karpenter:karpenter"]
    }
  }
}

resource "aws_iam_policy" "karpenter_controller" {
  name        = "KarpenterController-${var.cluster_name}"
  description = "Least-privilege policy for the Karpenter controller"

  # NOTE: trimmed for readability — the real policy needs ec2:RunInstances,
  # iam:PassRole, pricing:GetProducts, ssm:GetParameter, etc.
  # See: https://karpenter.sh/docs/getting-started/getting-started-with-karpenter/
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid      = "KarpenterEC2"
        Effect   = "Allow"
        Action   = ["ec2:RunInstances", "ec2:TerminateInstances", "ec2:Describe*",
                    "ec2:CreateTags", "ec2:CreateLaunchTemplate", "ec2:DeleteLaunchTemplate"]
        Resource = "*"
      },
      {
        Sid      = "KarpenterPricing"
        Effect   = "Allow"
        Action   = ["pricing:GetProducts"]
        Resource = "*"
      },
    ]
  })
}

# ---------------------------------------------------------------------------
# 2. Install Karpenter via Helm
# ---------------------------------------------------------------------------
resource "helm_release" "karpenter" {
  name             = "karpenter"
  repository       = "oci://public.ecr.aws/karpenter"
  chart            = "karpenter"
  version          = "1.0.0"
  namespace        = "karpenter"
  create_namespace = true

  set {
    name  = "settings.clusterName"
    value = var.cluster_name
  }
  set {
    name  = "settings.interruptionQueue"
    value = var.cluster_name
  }
  set {
    name  = "serviceAccount.annotations.eks\\.amazonaws\\.com/role-arn"
    value = module.karpenter_irsa.iam_role_arn
  }
}

# ---------------------------------------------------------------------------
# 3. EC2NodeClass — what Karpenter is ALLOWED to launch
# ---------------------------------------------------------------------------
resource "kubectl_manifest" "ec2_node_class" {
  depends_on = [helm_release.karpenter]

  yaml_body = <<-YAML
    apiVersion: karpenter.k8s.aws/v1
    kind: EC2NodeClass
    metadata:
      name: default
    spec:
      amiFamily: AL2023
      role: "KarpenterNodeRole-${var.cluster_name}"
      subnetSelectorTerms:
        - tags:
            karpenter.sh/discovery: "${var.cluster_name}"
      securityGroupSelectorTerms:
        - tags:
            karpenter.sh/discovery: "${var.cluster_name}"
      blockDeviceMappings:
        - deviceName: /dev/xvda
          ebs:
            volumeSize: 50Gi
            volumeType: gp3
            encrypted: true
  YAML
}

# ---------------------------------------------------------------------------
# 4. NodePool — HOW Karpenter should buy and recycle capacity
# ---------------------------------------------------------------------------
resource "kubectl_manifest" "node_pool" {
  depends_on = [kubectl_manifest.ec2_node_class]

  yaml_body = <<-YAML
    apiVersion: karpenter.sh/v1
    kind: NodePool
    metadata:
      name: default
    spec:
      template:
        spec:
          nodeClassRef:
            group: karpenter.k8s.aws
            kind: EC2NodeClass
            name: default
          requirements:
            # Spot first, On-Demand as fallback
            - key: karpenter.sh/capacity-type
              operator: In
              values: ["spot", "on-demand"]
            # Right-sized general-purpose instances only
            - key: node.kubernetes.io/instance-type
              operator: In
              values: ["m7i.large", "m7i.xlarge", "m7g.large", "m7g.xlarge"]
            - key: kubernetes.io/arch
              operator: In
              values: ["amd64", "arm64"]
      limits:
        cpu: 1000
        memory: 4000Gi
      disruption:
        # Aggressively reclaim empty / underutilized nodes
        consolidationPolicy: WhenEmptyOrUnderutilized
        consolidateAfter: 30s
        budgets:
          # Never disrupt more than 10% of nodes at once
          - nodes: "10%"
  YAML
}
