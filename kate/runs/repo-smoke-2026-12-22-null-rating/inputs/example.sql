-- Учебный набор: участник есть в таблице даже без оценки.
-- Ожидается: participants=10, responses=2, average_rating=5.
WITH survey (participant_id, rating) AS (
  VALUES (1, 5), (2, 5), (3, NULL), (4, NULL), (5, NULL),
         (6, NULL), (7, NULL), (8, NULL), (9, NULL), (10, NULL)
)
SELECT COUNT(*) AS participants,
       COUNT(rating) AS responses,
       AVG(rating) AS average_rating
FROM survey;
