"""Entry point for the Vercel-hosted private workspace."""

from app import app as app, validate_hosted_config

validate_hosted_config()
