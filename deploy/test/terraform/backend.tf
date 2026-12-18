terraform {
  backend "s3" {
    bucket       = "ies-tfstate-111111111111" # created by deploy/terraform/bootstrap
    key          = "test/platform.tfstate"
    region       = "eu-west-1"
    encrypt      = true
    use_lockfile = true # S3 native state locking
  }
}
