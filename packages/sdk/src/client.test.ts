jest.mock("axios", () => {
  const mockClient = {
    interceptors: {
      request: { use: jest.fn() },
      response: { use: jest.fn() },
    },
    get: jest.fn(),
    post: jest.fn(),
  };
  return {
    __esModule: true,
    default: {
      create: jest.fn(() => mockClient),
    },
  };
});

import axios from "axios";
import { ARTEFClient } from "./api/client";

describe("ARTEFClient", () => {
  beforeEach(() => jest.clearAllMocks());

  it("normalizes a base URL that already includes /api/v1", () => {
    new ARTEFClient({ baseURL: "https://example.test/api/v1/" });
    expect(axios.create).toHaveBeenCalledWith(
      expect.objectContaining({
        baseURL: "https://example.test",
      }),
    );
  });

  it("stores and clears access tokens", async () => {
    const client = new ARTEFClient({ baseURL: "https://example.test" });
    client.setToken("access-token");
    expect(client.getToken()).toBe("access-token");
    await client.logout();
    expect(client.getToken()).toBeNull();
  });

  it("creates a matrix using the JSON request body", async () => {
    const client = new ARTEFClient({ baseURL: "https://example.test" });
    const httpClient = (axios.create as jest.Mock).mock.results[0].value;
    const payload = {
      name: "Comparison",
      suite_id: "suite-id",
      test_case_ids: ["case-id"],
      configurations: [
        { model_provider: "provider", model_id: "model", target_agent_id: "agent-id" },
      ],
    };
    httpClient.post.mockResolvedValue({ data: { id: "matrix-id" } });

    await client.createMatrix(payload);

    expect(httpClient.post).toHaveBeenCalledWith("/api/v1/matrices", payload);
  });

  it("returns matrix lists in the API's array response shape", async () => {
    const client = new ARTEFClient({ baseURL: "https://example.test" });
    const httpClient = (axios.create as jest.Mock).mock.results[0].value;
    httpClient.get.mockResolvedValue({ data: [] });

    await expect(client.listMatrices({ limit: 5 })).resolves.toEqual([]);
    expect(httpClient.get).toHaveBeenCalledWith("/api/v1/matrices", {
      params: { limit: 5 },
    });
  });

  it("uses the implemented RAG evaluation route", async () => {
    const client = new ARTEFClient({ baseURL: "https://example.test" });
    const httpClient = (axios.create as jest.Mock).mock.results[0].value;
    const payload = {
      query: "What does this document say?",
      answer: "The document describes the service.",
      retrieved_docs: [{ content: "The document describes the service." }],
      ground_truth_docs: ["The document describes the service."],
    };
    httpClient.post.mockResolvedValue({ data: {} });

    await client.evaluateRAG(payload);

    expect(httpClient.post).toHaveBeenCalledWith("/api/v1/rag/evaluate", payload);
  });
});
