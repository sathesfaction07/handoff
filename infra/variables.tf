variable "project_id" {
  type        = string
  description = "Google Cloud project to deploy into."
}

variable "region" {
  type    = string
  default = "us-central1"
}

variable "model" {
  type        = string
  default     = "gemini-2.5-flash"
  description = "Gemini model name on Vertex AI."
}

variable "customer_api_url" {
  type        = string
  description = "Base URL of the customer's orders and accounts API."
}

variable "image_tag" {
  type    = string
  default = "latest"
}

variable "max_instances" {
  type        = number
  default     = 3
  description = "Upper bound on instances, which also bounds model spend under load."
}
