import os
import boto3
from dotenv import load_dotenv
load_dotenv()

def configure_api_key() -> None:
    local_key = os.getenv("GOOGLE_API_KEY")
    if local_key:
        return
        
    ssm_path = os.getenv("SSM_PARAMETER_PATH", "/regtech/google-api-key")
    ssm = boto3.client("ssm", region_name=os.getenv("AWS_REGION", "us-east-1"))

    try:
        response = ssm.get_parameter(Name=ssm_path, WithDecryption=True)
    except Exception as e:
        raise RuntimeError(
            f"Failed to load API key from SSM path {ssm_path}. "
            f"Check IAM permissions (ssm:GetParameter, kms:Decrypt)."
        ) from e
    
    os.environ["GOOGLE_API_KEY"] = response["Parameter"]["Value"]
