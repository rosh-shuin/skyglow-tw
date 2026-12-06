"""Short-range cloud-sea probabilities (雲海、琉璃光): for every spot and each of the next 24 clock hours, the chance
that a cloud deck lies below the spot, from what is known at the time of the forecast.

- `sat`: Himawari-9 cloud products around each spot, every hour: the truth the model learns from and the current
  state it starts from.
- `nwp`: model forecasts as they were published at the time (archived runs for the past, the live fetch for now).
- `model`: one logistic regression per lead time, checked on blocks of days it was not fitted on.
- `store`: the tables, and `run` ties them to the hourly and nightly jobs.
"""
