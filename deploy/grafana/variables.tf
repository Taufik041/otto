variable "grafana_url" {
  description = "The Grafana Cloud stack, e.g. https://taufik.grafana.net"
  type        = string
}

variable "region" {
  type    = string
  default = "ap-south-1"
}
