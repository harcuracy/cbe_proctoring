import api from "./api";

export const getProctorStatus = async () => {
  const response = await api.get("/proctor/status");
  return response.data;
};