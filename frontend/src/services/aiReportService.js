import api from "./api";

export const getAIReports = async () => {
  const response = await api.get("/ai-reports/");
  return response.data;
};

export const getAISummary = async () => {
  const response = await api.get("/ai-reports/summary");
  return response.data;
};