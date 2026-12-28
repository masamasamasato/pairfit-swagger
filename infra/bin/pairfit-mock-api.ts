#!/usr/bin/env node
import * as cdk from "aws-cdk-lib";
import { PairfitMockApiStack } from "../lib/pairfit-mock-api-stack";

const app = new cdk.App();

new PairfitMockApiStack(app, "PairfitMockApiStack", {
  description: "PairFit 開発用モック API（AWS API Gateway REST API のモック統合）",
});
