/** A few places in the form of data/places.json, for the tests. */
import { prepare } from "./texasPlaces.js";

export const list = prepare({
  counties: [
    ["Harris", 29.86, -95.39, -58, -37, 48, 31], ["Bexar", 29.45, -98.52, -29, -34, 40, 31], ["Dallas", 32.77, -96.78, -26, -22, 26, 22],
    ["Travis", 30.33, -97.78, -39, -31, 41, 30], ["Tarrant", 32.77, -97.29, -26, -22, 26, 22], ["El Paso", 31.77, -106.24, -41, -39, 33, 23],
    ["Collin", 33.19, -96.57, -28, -21, 28, 22], ["Nueces", 27.74, -97.52, -42, -20, 48, 24], ["Hidalgo", 26.4, -98.18, -42, -36, 32, 39],
    ["Brazos", 30.66, -96.3, -28, -34, 23, 31], ["Houston", 31.32, -95.42, -34, -28, 36, 36],
  ],
  // The one with the most people first.
  cities: [
    ["Houston", 0, 0, 29.78, -95.39, -40, -26, 38, 33], ["San Antonio", 1, 0, 29.46, -98.53, -29, -24, 24, 28],
    ["Dallas", 2, 0, 32.79, -96.77, -23, -18, 31, 23], ["Austin", 3, 0, 30.3, -97.75, -19, -20, 21, 22],
    ["Fort Worth", 4, 0, 32.78, -97.35, -25, -23, 32, 27], ["El Paso", 5, 0, 31.85, -106.43, -22, -23, 23, 19],
    ["Corpus Christi", 7, 0, 27.75, -97.17, -51, -18, 13, 16], ["Plano", 6, 0, 33.05, -96.75, -11, -7, 13, 7],
    ["McKinney", 6, 0, 33.2, -96.67, -14, -8, 14, 11], ["McAllen", 8, 0, 26.23, -98.25, -8, -12, 7, 11],
    ["Richardson", 2, 0, 32.97, -96.71, -6, -5, 7, 6], ["College Station", 9, 0, 30.59, -96.3, -13, -10, 12, 9],
    ["Highland Park", 2, 0, 32.83, -96.8, -2, -2, 2, 2], ["Dalhart", 0, 0, 36.06, -102.52, -3, -3, 3, 3],
    ["Mission", 8, 0, 26.2, -98.32, -5, -7, 6, 8], ["West Dallas", 2, 1, 32.78, -96.87, -2, -2, 2, 2],
  ],
  zips: [
    ["75024", 7, 6, 33.08, -96.8, -4, -4, 5, 5], ["75074", 7, 6, 33.03, -96.67, -4, -4, 5, 5], ["75201", 2, 2, 32.79, -96.8, -2, -1, 1, 2],
    ["78701", 3, 3, 30.27, -97.74, -2, -2, 2, 2], ["77901", -1, 7, 28.8, -96.98, -9, -9, 9, 9],
  ],
}, {
  airports: [
    ["Dallas Fort Worth International Airport", "Dallas", 32.9, -97.04, ["DFW"]], ["William P. Hobby Airport", "Houston", 29.65, -95.28, ["HOU", "Hobby"]],
    ["Dallas Love Field", "Dallas", 32.85, -96.85, ["DAL", "Love Field"]], ["George Bush Intercontinental Airport", "Houston", 29.99, -95.34, ["IAH"]],
  ],
  colleges: [["University of Texas at Austin", "Austin", 30.28, -97.73, ["UT"]], ["Texas A&M University", "College Station", 30.62, -96.34, ["TAMU"]], ["Southern Methodist University", "Dallas", 32.84, -96.78, []], ["Rice University", "Houston", 29.72, -95.4, []], ["Baylor University", "Waco", 31.55, -97.12, []]],
  hospitals: [
    ["Parkland Memorial Hospital", "Dallas", 32.81, -96.84, []], ["Baylor University Medical Center", "Dallas", 32.79, -96.78, []],
    ["Cook Children's Medical Center", "Fort Worth", 32.74, -97.34, []], ["Methodist Hospital Stone Oak", "San Antonio", 29.62, -98.48, []],
    ["HCA Houston Healthcare Clear Lake", "Webster", 29.54, -95.13, ["Clear Lake Regional Medical Center"]],
  ],
});

/** Answers of the place search, from [name, where, layer, source]. */
export const found = (...places) => places.map(([name, context, kind = "place", source = "openstreetmap"], i) => (
  { kind, name, context, source, id: `${source}:${name}:${i}` }
));
