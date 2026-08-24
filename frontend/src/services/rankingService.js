import api from "./api";

export const getRankings = async () => {
  const response = await api.get("/ranking/");
  return response.data;
};