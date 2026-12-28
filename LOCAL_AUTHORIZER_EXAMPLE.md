# Test a Lambda authorizer locally

This example runs a REST API with a TOKEN Lambda authorizer using SAM CLI and Docker.
The token is a local demonstration value, not a production authentication mechanism.
Do not deploy this example or use its token to protect real resources.

## Prerequisites

Install [AWS SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html), Python 3.12, and Docker with Linux containers, and start Docker. No AWS credentials or deployment are required.

Create an empty directory and save the following files in it.

`template.yaml`:

```yaml
AWSTemplateFormatVersion: '2010-09-09'
Transform: AWS::Serverless-2016-10-31
Resources:
  ExampleApi:
    Type: AWS::Serverless::Api
    Properties:
      StageName: local
      Auth:
        DefaultAuthorizer: Token
        Authorizers:
          Token:
            FunctionPayloadType: TOKEN
            FunctionArn: !GetAtt AuthorizerFunction.Arn
            Identity:
              Header: Authorization
  AuthorizerFunction:
    Type: AWS::Serverless::Function
    Properties:
      CodeUri: .
      Handler: app.authorizer
      Runtime: python3.12
  ProtectedFunction:
    Type: AWS::Serverless::Function
    Properties:
      CodeUri: .
      Handler: app.handler
      Runtime: python3.12
      Events:
        Api:
          Type: Api
          Properties:
            RestApiId: !Ref ExampleApi
            Path: /hello
            Method: GET
```

`app.py`:

```python
import json


def authorizer(event, context):
    effect = "Allow" if event["authorizationToken"] == "local-demo-token" else "Deny"
    return {
        "principalId": "local-user",
        "policyDocument": {
            "Version": "2012-10-17",
            "Statement": [{
                "Action": "execute-api:Invoke",
                "Effect": effect,
                "Resource": event["methodArn"],
            }],
        },
    }


def handler(event, context):
    return {"statusCode": 200, "body": json.dumps({"message": "Hello"})}
```

Ensure port 3000 is available. From the directory containing both files, build
and start the local API:

```sh
sam build
sam local start-api --port 3000
```

In another terminal, send requests with curl (on Windows PowerShell use `curl.exe`):

```sh
curl -i -H "Authorization: local-demo-token" http://127.0.0.1:3000/hello
curl -i http://127.0.0.1:3000/hello
curl -i -H "Authorization: invalid" http://127.0.0.1:3000/hello
```

The requests return, respectively:

- HTTP 200 with `{"message": "Hello"}`.
- HTTP 401 with `{"message":"Unauthorized"}` when the identity header is missing.
- HTTP 403 with `{"message":"User is not authorized to access this resource"}`
  when the authorizer returns a deny policy.

Local authorizer behavior may differ from deployed API Gateway behavior. Test
application-critical authorization against AWS before production use.

Stop the API with Ctrl+C in the terminal running `sam local start-api`.
