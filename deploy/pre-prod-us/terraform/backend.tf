terraform {
  backend "s3" {
    bucket       = "ies-tfstate-222222222222" # created by deploy/terraform/bootstrap
    key          = "pre-prod-us/platform.tfstate"
    region       = "eu-west-1"
    encrypt      = true
    use_lockfile = true # S3 native state locking
  }
}
