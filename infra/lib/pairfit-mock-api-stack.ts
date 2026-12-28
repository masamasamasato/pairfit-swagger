import * as path from "node:path";
import * as cdk from "aws-cdk-lib";
import * as apigateway from "aws-cdk-lib/aws-apigateway";
import { Construct } from "constructs";

export class PairfitMockApiStack extends cdk.Stack {
  constructor(scope: Construct, id: string, props?: cdk.StackProps) {
    super(scope, id, props);

    const api = new apigateway.SpecRestApi(this, "PairFitMockApi", {
      restApiName: "pairfit-mock-api",
      apiDefinition: apigateway.ApiDefinition.fromAsset(
        path.join(__dirname, "..", "..", "openapi", "apigw-mock.yaml"),
      ),
      deployOptions: {
        stageName: "dev",
      },
    });

    new cdk.CfnOutput(this, "MockApiBaseUrl", {
      description: "開発用モック API のベース URL",
      value: `https://${api.restApiId}.execute-api.${cdk.Aws.REGION}.${cdk.Aws.URL_SUFFIX}/dev`,
    });
    new cdk.CfnOutput(this, "MockApiId", {
      description: "API Gateway REST API の ID",
      value: api.restApiId,
    });
  }
}
